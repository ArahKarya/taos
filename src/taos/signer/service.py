"""Inti signer: permintaan → keputusan kebijakan → tanda tangan → log keputusan.

Kerja jaringan (baca ALT lewat RPC, quote acuan) dilakukan SEBELUM lock (review L2): hanya untuk
`swap` yang diizinkan, dengan tenggat total. Keputusan dan pencatatannya diserialkan dengan satu
lock agar batas harian tidak bisa dilewati oleh permintaan paralel. Baris `signed` ditulis SEBELUM
transaksi bertanda tangan dikirim balik; bila pencatatan gagal, permintaan ditolak (fail-closed).
"""

import base64
import dataclasses
import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from solders.transaction import VersionedTransaction

from taos.config.signer_schema import SignerConfig
from taos.signer import policy
from taos.signer.alt import LookupTables, resolve_lookup_tables
from taos.signer.key import WalletKey
from taos.signer.ledger import DecisionRecord, SignerLedger
from taos.signer.protocol import (
    MAX_REQUEST_BYTES,
    RequestError,
    SignRequest,
    parse_line,
    parse_sign_request,
)
from taos.signer.quotes import ReferenceQuoteError, ReferenceQuotes
from taos.signer.txview import PolicyViolation, TxView, decode_transaction

_log = logging.getLogger("taos.signer")
Clock = Callable[[], datetime]
Reply = dict[str, str]
INTERNAL_ERROR = "internal signer error; see the signer log"
# Permintaan yang boleh sedang membaca ALT/quote bersamaan (server melayani maks 4 koneksi).
MAX_NETWORK_CHECKS = 2


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SignerService:
    def __init__(  # noqa: PLR0913 - dependensi signer, yang opsional keyword-only
        self,
        key: WalletKey,
        config: SignerConfig,
        ledger: SignerLedger,
        *,
        quotes: ReferenceQuotes,
        tables: LookupTables,
        clock: Clock = _utc_now,
    ) -> None:
        self._key = key
        self._config = config
        self._ledger = ledger
        self._quotes = quotes
        self._tables = tables
        self._clock = clock
        self._lock = threading.Lock()
        self._network = threading.BoundedSemaphore(MAX_NETWORK_CHECKS)
        self._rejections: tuple[str, int] = ("", 0)  # (menit UTC, jumlah baris tertulis)

    @property
    def pubkey(self) -> str:
        return str(self._key.pubkey)

    def handle_line(self, line: bytes) -> Reply:
        """Satu baris permintaan → satu jawaban. Tidak pernah melempar."""
        try:
            if len(line) > MAX_REQUEST_BYTES:
                raise RequestError("request too large")
            body = parse_line(line)
            return self._dispatch(body)
        except RequestError as exc:
            return self._reject_unparsed(str(exc))
        except Exception:
            # Termasuk RecursionError dsb. (review L4): thread tetap hidup dan penolakan dicatat.
            _log.exception("signer request failed")
            with self._lock:
                self._record(DecisionRecord(self._clock(), "rejected", INTERNAL_ERROR))
            return {"rejected": INTERNAL_ERROR}

    def _dispatch(self, body: dict[str, Any]) -> Reply:
        op = body.get("op")
        if op == "pubkey":
            return {"pubkey": self.pubkey}
        if op != "sign":
            raise RequestError("op must be 'pubkey' or 'sign'")
        return self.sign(parse_sign_request(body))

    def _reject_unparsed(self, reason: str) -> Reply:
        with self._lock:
            self._record(DecisionRecord(self._clock(), "rejected", reason))
        _log.warning("signer rejected a malformed request: %s", reason)
        return {"rejected": reason}

    def sign(self, request: SignRequest) -> Reply:
        try:
            view = decode_transaction(request.tx)
        except PolicyViolation as exc:
            return self._reject(request, None, exc)
        try:
            view, reference = self._prepare(view, request)
        except PolicyViolation as exc:
            return self._reject(request, view.message_hash, exc)
        with self._lock:
            now = self._clock()
            base = dataclasses.replace(_base_record(now, request), message_hash=view.message_hash)
            try:
                approval = self._evaluate(view, request, now)
                self._check_reference(request, approval, reference)
            except PolicyViolation as exc:
                return self._reject_locked(base, request, exc)
            signed = self._sign(view)
            self._ledger.record(
                dataclasses.replace(
                    base,
                    decision="signed",
                    reason="policy passed",
                    in_amount=approval.in_amount,
                    fee_lamports=approval.fee_lamports,
                )
            )
        _log.info("signer signed %s of %s", request.context.purpose, approval.in_amount)
        return {"signed_tx": signed}

    def _prepare(self, view: TxView, request: SignRequest) -> tuple[TxView, int | None]:
        """Tanpa lock: baca ALT dan quote acuan, hanya untuk swap yang diizinkan (L2).

        Pra-cek murah dulu (L5): signer dan bentuk route Jupiter harus sah sebelum ada panggilan
        jaringan, dan paling banyak `MAX_NETWORK_CHECKS` permintaan berjaringan berjalan bersamaan.
        """
        ctx = request.context
        if ctx.purpose != "swap" or not self._config.allow_swap:
            return view, None
        policy.precheck_swap(view, self._key.pubkey)
        if not self._network.acquire(blocking=False):
            raise PolicyViolation("signer busy with network checks; try again")
        try:
            resolved = resolve_lookup_tables(view, self._tables)
            reference = self._quotes.reference_out(ctx.input_mint, ctx.output_mint, ctx.in_amount)
        except ReferenceQuoteError as exc:
            raise PolicyViolation(str(exc)) from None
        finally:
            self._network.release()
        return resolved, reference

    def _reject(self, request: SignRequest, message_hash: str | None, exc: Exception) -> Reply:
        with self._lock:
            base = _base_record(self._clock(), request)
            return self._reject_locked(
                dataclasses.replace(base, message_hash=message_hash), request, exc
            )

    def _reject_locked(self, base: DecisionRecord, request: SignRequest, exc: Exception) -> Reply:
        self._record(dataclasses.replace(base, reason=str(exc)))
        _log.warning("signer rejected %s: %s", request.context.purpose, exc)
        return {"rejected": str(exc)}

    def _evaluate(self, view: TxView, request: SignRequest, now: datetime) -> policy.Approval:
        usage = _LedgerUsage(self._ledger, now.date().isoformat())
        return policy.evaluate(view, request.context, self._key.pubkey, self._config, usage)

    def _check_reference(
        self, request: SignRequest, approval: policy.Approval, reference: int | None
    ) -> None:
        """min_out dari route wajib dekat quote acuan milik signer sendiri (H2)."""
        if request.context.purpose != "swap":
            return
        if reference is None:
            raise PolicyViolation("reference quote unavailable")
        required = reference * (10_000 - self._config.max_slippage_bps) // 10_000
        if approval.min_out < required:
            raise PolicyViolation(
                f"Jupiter minimum output {approval.min_out} is below the signer's reference "
                f"quote minimum {required}"
            )

    def _sign(self, view: TxView) -> str:
        signed = VersionedTransaction(view.message, [self._key.signer()])
        return base64.b64encode(bytes(signed)).decode("ascii")

    def _record(self, rec: DecisionRecord) -> None:
        """Catat penolakan; di atas batas per menit hanya penghitung agregat yang naik (M3).

        Penolakan tetap dijawab walau pencatatannya gagal; yang wajib tercatat adalah `signed`.
        """
        minute = rec.decided_at.strftime("%Y-%m-%dT%H:%M")
        current, written = self._rejections
        written = written if current == minute else 0
        try:
            if written >= self._config.max_logged_rejections_per_minute:
                self._ledger.suppress_rejection(minute)
            else:
                self._ledger.record(rec)
                written += 1
        except Exception:
            _log.exception("signer could not record a rejection")
        self._rejections = (minute, written)


class _LedgerUsage:
    def __init__(self, ledger: SignerLedger, day: str) -> None:
        self._ledger = ledger
        self._day = day

    def signed_amount(self, mint: str) -> Decimal:
        return self._ledger.signed_on(mint, self._day)

    def fee_lamports(self) -> int:
        return self._ledger.fee_lamports_on(self._day)


def _base_record(now: datetime, request: SignRequest) -> DecisionRecord:
    ctx = request.context
    return DecisionRecord(
        decided_at=now,
        decision="rejected",
        reason="",
        purpose=ctx.purpose,
        input_mint=ctx.input_mint,
        output_mint=ctx.output_mint,
        in_amount_units=str(ctx.in_amount),
        min_out_amount=str(ctx.min_out_amount),
    )
