"""Venue Solana live (F7-3, #130): swap spot lewat Jupiter, ditandatangani `taos signer`.

Alur `place` (order market saja, spot long, B44):
1. quote ExactIn Jupiter lewat jalur order (AMM dipin `PINNED_DEXES`), batas impact seperti
   paper DEX (`slippage_bps` untuk pembuka, `emergency_slippage_pct` untuk pengurang);
2. `POST /swap/v1/swap` -> transaksi tanpa tanda tangan + `lastValidBlockHeight`;
3. `SignContext` dari quote yang SAMA (unit bulat; mint wSOL untuk SOL) -> signer. Penolakan
   signer = order ditolak; signer tidak tersedia = `VenueBackoffError` (pasti tidak terkirim);
4. signature, blockhash, dan lastValidBlockHeight dicatat di `solana_swaps` SEBELUM dikirim;
5. kirim sekali (`SolanaRpc.send_transaction`), lalu `await_confirmation`;
6. fill dibaca dari perubahan saldo transaksi (`fills_from_transaction`), BUKAN dari quote.

Idempotensi (docs/specs/F7-dex-solana.md §F7-3): signature = id order venue. Hasil tidak pasti
(UNKNOWN, kirim tidak pasti, atau penolakan kirim yang tidak membuktikan apa pun) membuat order
tetap SUBMITTED; OMS menanyakan lagi lewat `get_order`. SATU-SATUNYA jalan membangun swap baru
adalah konfirmasi EXPIRED atau FAILED (atau penolakan kirim `safe_to_rebuild`). Selama ada swap
yang belum pasti, `place` untuk order lain ditolak dengan `VenueBackoffError`, sehingga exit
guardian/panic pun tidak pernah menggandakan swap.

Swap live mati kecuali `signer.allow_swap` DAN `venues.<v>.live_swaps_acknowledged` (B45: swap
mainnet di luar cakupan F7). Selama mati, setiap order ditolak tanpa jaringan dan posisi DEX
harus ditutup manual.

Setelah baris pending ditulis, `place` tidak pernah melempar (review H1): error apa pun = order
tetap SUBMITTED. Swap yang belum pasti lebih dari `stuck_alert_after`, atau yang mendarat tetapi
fill-nya tidak terbaca, memicu peringatan operator sekali (`notify`, outbox Telegram) dan
diselesaikan dengan `taos dex resolve` (review M2). lastValidBlockHeight dari Jupiter harus di
(tinggi blok sekarang, + `max_valid_blocks`]; selain itu ditolak sebelum ditandatangani.

Fee (review M3): fee jaringan + sewa akun token yang dibiayai wallet. Base SOL: dicatat dalam SOL
(OMS mengurangkannya dari posisi beli dan menilainya di harga fill). Base lain: dikonversi ke
token quote dengan harga SOL acuan (`sol_price`), dibulatkan ke atas; tanpa harga, fill ditunda.
Fee transaksi FAILED (terbakar walau swap tidak terjadi, B56): lamport dari `meta.fee` disimpan di
baris swap (`fee_lamports`, nilai SOL di `failed_fee`) dan dilaporkan ke OMS lewat
`fetch_tx_fees` (`solana_tx_fees`), yang membukukannya sekali ke PnL terealisasi posisi simbol itu
(sehingga masuk ekuitas, R15/R16, dan laporan). Transaksi yang tidak pernah mendarat (EXPIRED)
tidak dilaporkan. Fee tanpa harga/meta dilaporkan tanpa nilai: OMS menahannya tertunda dan
menolak order pembuka sampai nilainya ada. Fee jual base SOL keluar dari SOL di luar posisi
(dibayar cadangan `sol_fee_reserve`) dan tampil sebagai dust di rekonsiliasi.

Saldo (`solana_wallet`): satu `getMultipleAccounts` untuk wallet + ATA semua mint terdaftar; wSOL
di ATA dihitung sebagai SOL. Konfirmasi memakai commitment `confirmed`; setiap `fetch_fills`
memeriksa ulang fill yang belum dicek di `finalized` (`solana_finality`): fill yang hilang karena
fork ditandai `suspect` dan operator diberi tahu, posisi journal tidak diubah otomatis.

Penolakan kirim yang tidak membuktikan apa pun (mis. `insufficient_funds`, #142): order tetap
SUBMITTED tanpa menunggu `confirm_timeout`, alasannya dicatat di baris, dan baru EXPIRED setelah
blockhash-nya kedaluwarsa; tidak ada swap kedua sebelum itu. `insufficient_funds` juga memicu
peringatan operator (isi SOL wallet). Pemeriksaan "swap pending" hanya per proses + tabel swap;
dua proses yang memakai profil sama dicegah lock profil (`run.lock`), bukan oleh venue.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Protocol

from taos.domain.onchain import NATIVE_SOL_MINT, Token, from_units
from taos.domain.types import (
    Balance,
    Fill,
    MarketRules,
    OrderStatus,
    PriceQuote,
    VenueAck,
    VenueOrder,
)
from taos.marketdata.jupiter import LiveSwapQuote
from taos.marketdata.source import MarketDataError
from taos.signer.client import SignerRejectedError, SignerUnavailableError
from taos.signer.protocol import SignContext
from taos.venues.base import (
    OrderRequest,
    TxFeeEvent,
    VenueBackoffError,
    VenueCapabilities,
    VenueError,
)
from taos.venues.solana_codec import (
    SOL_DECIMALS,
    SendRejectedError,
    SendUncertainError,
    blockhash_of,
    signature_of,
)
from taos.venues.solana_confirm import (
    Confirmation,
    ConfirmationKind,
    ConfirmationRpc,
    ExpiryPolicy,
    await_confirmation,
)
from taos.venues.solana_fills import TxBalanceChanges, fills_from_transaction
from taos.venues.solana_finality import DEFAULT_MARGIN_SLOTS, FinalityChecker, FinalityRpc
from taos.venues.solana_jupiter import PINNED_DEXES, BuiltSwap
from taos.venues.solana_swaps import SwapFill, SwapOrder, SwapRow, SwapStore
from taos.venues.solana_tx_fees import FailedFeeReporter, owner_fee_lamports, read_fee_lamports
from taos.venues.solana_wallet import (
    OwnerTokensRpc,
    outside_ata_warnings,
    read_balances,
)

_log = logging.getLogger("taos.venues.solana")
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
PRICE_STEP = Decimal("1e-12")
BACKOFF_FIRST_S = 2
BACKOFF_MAX_S = 30
DISABLED_REASON = (
    "live swaps are disabled (B45: needs signer.allow_swap and venues.{venue}"
    ".live_swaps_acknowledged); DEX positions must be closed manually"
)


class LiveQuoteSource(Protocol):
    """Yang dibutuhkan venue live dari `JupiterQuoteSource`."""

    @property
    def tokens(self) -> Mapping[str, Token]: ...

    def pair(self, symbol: str) -> tuple[Token, Token]: ...

    def market_rules(self, symbol: str) -> MarketRules: ...

    def cached_quote(self, symbol: str) -> PriceQuote | None: ...

    def live_swap_quote(
        self, input_symbol: str, output_symbol: str, amount: Decimal, *, dexes: str
    ) -> LiveSwapQuote: ...

    def sol_price(self) -> Decimal: ...


class SwapBuilder(Protocol):
    def build(self, raw_quote: str, user_public_key: str) -> BuiltSwap: ...


class TxSigner(Protocol):
    """`taos.signer.client.SignerClient`; venue tidak pernah melihat kunci."""

    def pubkey(self) -> str: ...

    def sign(self, unsigned_tx_b64: str, context: SignContext) -> str: ...


class DexRpc(ConfirmationRpc, OwnerTokensRpc, FinalityRpc, Protocol):
    def send_transaction(self, signed_tx_b64: str) -> str: ...


@dataclass(frozen=True)
class LiveDexSettings:
    swaps_enabled: bool
    slippage_bps: int
    emergency_slippage_pct: Decimal
    confirm_timeout: timedelta = timedelta(seconds=45)
    poll_interval: timedelta = timedelta(seconds=2)
    expiry: ExpiryPolicy = field(default_factory=ExpiryPolicy)
    sol_fee_reserve: Decimal = Decimal("0.01")  # SOL yang tidak pernah dijual (fee transaksi)
    stuck_alert_after: timedelta = timedelta(minutes=10)
    # Blockhash Solana berlaku ~150 blok; lastValid dari Jupiter di luar jendela ini = tolak.
    max_valid_blocks: int = 300
    # Fill yang tidak terlihat di finalized sejauh ini di atas slot-nya = dicurigai (fork).
    finality_margin_slots: int = DEFAULT_MARGIN_SLOTS


@dataclass(frozen=True)
class _Plan:
    order: SwapOrder
    quote: LiveSwapQuote


class _RejectedError(Exception):
    """Order ditolak sebelum transaksi dikirim (dicatat, dijawab sebagai ack ditolak)."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


class SolanaDexVenue:
    def __init__(  # noqa: PLR0913 - keyword-only, injeksi bagian-bagian venue
        self,
        name: str,
        *,
        source: LiveQuoteSource,
        builder: SwapBuilder,
        signer: TxSigner,
        rpc: DexRpc,
        store: SwapStore,
        settings: LiveDexSettings,
        clock: Callable[[], datetime] = _utcnow,
        notify: Callable[[str], None] | None = None,
    ) -> None:
        self.name = name
        self._source = source
        self._builder = builder
        self._signer = signer
        self._rpc = rpc
        self._store = store
        self._settings = settings
        self._clock = clock
        self._wallet: str | None = None
        self._notify = notify
        self._alerted: set[str] = set()
        self._failures: dict[str, tuple[int, datetime]] = {}
        self._finality = FinalityChecker(name, rpc=rpc, store=store, clock=clock, notify=notify,
                                         margin_slots=settings.finality_margin_slots)  # fmt: skip
        self._fees = FailedFeeReporter(name, store=store, rpc=rpc, source=source,
                                       wallet=lambda: self.wallet,
                                       sol_symbol=self._sol_symbol)  # fmt: skip

    # --- Venue: informasi ------------------------------------------------------------------

    def capabilities(self) -> VenueCapabilities:
        return VenueCapabilities(native_stop=False)  # DEX tanpa stop native: stop guardian

    def market_rules(self, symbol: str) -> MarketRules:
        return self._source.market_rules(symbol)

    def is_tradable(self, symbol: str) -> bool:
        try:
            return self._source.cached_quote(symbol) is not None
        except Exception:
            return False

    @property
    def wallet(self) -> str:
        if self._wallet is None:
            try:
                self._wallet = self._signer.pubkey()
            except SignerUnavailableError as exc:
                # Tanpa pubkey tidak ada yang bisa dibangun: pasti tidak terkirim.
                raise VenueBackoffError(f"signer unavailable: {exc}") from None
        return self._wallet

    def balances(self) -> Mapping[str, Balance]:
        """Saldo wallet untuk mint terdaftar dalam satu panggilan RPC (`solana_wallet`)."""
        return read_balances(self._rpc, self.wallet, self._source.tokens)

    def unbooked_fees(self) -> Mapping[str, Decimal]:
        """Fee swap FAILED per aset yang belum dibukukan OMS (`tx_fees`, B56)."""
        return self._store.unbooked_failed_fees()[0]

    def fetch_tx_fees(self, since: datetime) -> tuple[TxFeeEvent, ...]:
        """Fee swap yang mendarat GAGAL sejak `since` (B56; lihat `solana_tx_fees`)."""
        try:
            return self._fees.events(since)
        except VenueError:
            raise
        except Exception as exc:
            _log.exception("reading failed-swap fees failed")
            raise VenueError(f"failed-swap fees unavailable: {exc}", transient=True) from None

    def open_orders(self) -> tuple[VenueOrder, ...]:
        return tuple(_venue_order(r) for r in self._store.with_status("pending"))

    def get_order(self, client_order_id: str) -> VenueOrder | None:
        row = self._store.get(client_order_id)
        return None if row is None else _venue_order(self._settle_quick(row))

    def fetch_fills(self, since: datetime) -> tuple[Fill, ...]:
        for row in self._store.with_status("pending"):
            self._settle_quick(row)
        self._check_finality()
        return tuple(self._fill(row) for row in self._store.confirmed_since(since))

    def _check_finality(self) -> None:
        """Fill confirmed yang hilang/berubah di finalized: tandai + peringatan, posisi tetap.
        Terbatas per panggilan (`solana_finality`); error apa pun tidak menggagalkan sinkron."""
        try:
            self._finality.run()
        except Exception:
            _log.exception("finality check failed; retried on the next sync")

    def token_account_warnings(self) -> tuple[str, ...]:
        """Saldo token di akun milik wallet yang BUKAN ATA (tidak dihitung `balances`)."""
        return outside_ata_warnings(self._rpc, self.wallet, self._source.tokens)

    def cancel(self, client_order_id: str) -> VenueAck:
        row = self._store.get(client_order_id)
        status: OrderStatus = "EXPIRED" if row is None else _status(row)
        return VenueAck(client_order_id, False, status, None if row is None else row.signature,
                        "a submitted swap cannot be cancelled")  # fmt: skip

    # --- Venue: penempatan -----------------------------------------------------------------

    def place(self, order: OrderRequest) -> VenueAck:
        existing = self._store.get(order.client_order_id)
        if existing is not None:  # idempoten (FR-OMS-02): tidak pernah swap kedua
            return _ack(self._settle_quick(existing))
        try:
            self._precheck(order)
            self._check_backoff(order.symbol)
            self._block_while_pending()
            plan = self._plan(order)
            built, signed = self._signed(plan)
        except _RejectedError as exc:
            return _ack(self._store.insert_rejected(_unplanned(order), str(exc)))
        row = self._store.insert_pending(
            plan.order, signature=signature_of(signed), blockhash=blockhash_of(signed),
            last_valid_block_height=built.last_valid_block_height,
        )  # fmt: skip
        # Sejak baris pending ada, transaksi mungkin sudah beredar: `place` tidak boleh gagal
        # lagi (OMS akan menandainya ditolak dan berhenti bertanya). Error apa pun = tetap
        # SUBMITTED; nasibnya ditanyakan lewat get_order (review #130 H1).
        try:
            settled = self._send_and_confirm(row, signed)
        except Exception:
            _log.exception("swap %s sent; outcome unread, keeping it pending", row.signature)
            settled = row
        return _ack(self._track(settled))

    def _precheck(self, order: OrderRequest) -> None:
        if not self._settings.swaps_enabled:
            raise _RejectedError(DISABLED_REASON.format(venue=self.name))
        if order.type != "market":
            raise _RejectedError("DEX venue accepts market (swap) orders only; stops are guarded")
        try:
            self._source.pair(order.symbol)
        except LookupError:
            raise _RejectedError(f"unknown symbol {order.symbol}") from None

    def _check_backoff(self, symbol: str) -> None:
        state = self._failures.get(symbol)
        if state is not None and self._clock() < state[1]:
            raise VenueBackoffError(f"swaps for {symbol} are backing off after {state[0]}"
                                    " failed swap(s)")  # fmt: skip

    def _track(self, row: SwapRow) -> SwapRow:
        """Jeda per simbol setelah swap gagal/kedaluwarsa (2, 4, 8 ... maks 30 s)."""
        symbol = row.order.symbol
        if row.status == "confirmed":
            self._failures.pop(symbol, None)
        elif row.status in {"failed", "expired"}:
            count = self._failures.get(symbol, (0, self._clock()))[0] + 1
            delay = min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2 ** (count - 1))
            self._failures[symbol] = (count, self._clock() + timedelta(seconds=delay))
        return row

    def _alert(self, key: str, text: str) -> None:
        """Peringatan operator (outbox Telegram) sekali per kejadian; gagal kirim = log saja."""
        _log.error(text)
        if self._notify is None or key in self._alerted:
            return
        self._alerted.add(key)
        try:
            self._notify(text)
        except Exception:
            _log.exception("operator alert failed")

    def _block_while_pending(self) -> None:
        for row in self._store.with_status("pending"):
            if self._settle_quick(row).status == "pending":
                raise VenueBackoffError(
                    f"swap {row.signature} ({row.client_order_id}) is still unconfirmed; no new"
                    " swap until it confirms, fails, or its blockhash expires"
                )

    # --- rencana: quote dan batas ----------------------------------------------------------

    def _plan(self, order: OrderRequest) -> _Plan:
        base, quote_token = self._source.pair(order.symbol)
        cached = self._source.cached_quote(order.symbol)
        if cached is None:
            raise VenueBackoffError(f"no fresh Jupiter quote for {order.symbol}; feed lagging")
        if order.side == "buy":
            source, target = quote_token, base
            amount = (order.qty * cached.ask).quantize(quote_token.step, rounding=ROUND_FLOOR)
        else:
            source, target, amount = base, quote_token, order.qty
            self._check_holdings(base, order.qty)
        live = self._quote(source, target, amount)
        self._check_impact(order, live, cached)
        swap = SwapOrder(order.client_order_id, order.symbol, order.side, order.qty,
                         source.mint, target.mint, live.in_units,
                         live.min_out_units)  # fmt: skip
        return _Plan(swap, live)

    def _check_holdings(self, base: Token, qty: Decimal) -> None:
        held = self.balances().get(base.symbol)
        if held is None or held.free < qty:
            raise _RejectedError(
                f"cannot sell more {base.symbol} than the wallet holds (no shorts)"
            )
        reserve = self._settings.sol_fee_reserve
        if base.mint == NATIVE_SOL_MINT and held.free - qty < reserve:
            raise _RejectedError(f"selling {qty} SOL would leave less than the {reserve} SOL"
                                 " fee reserve")  # fmt: skip

    def _quote(self, source: Token, target: Token, amount: Decimal) -> LiveSwapQuote:
        try:
            return self._source.live_swap_quote(source.symbol, target.symbol, amount,
                                                dexes=PINNED_DEXES)  # fmt: skip
        except MarketDataError as exc:
            if exc.transient:  # tidak ada quote = tidak ada swap: pasti tidak terkirim
                raise VenueBackoffError(f"Jupiter quote unavailable: {exc}") from None
            raise _RejectedError(f"Jupiter quote failed: {exc}") from None

    def _check_impact(self, order: OrderRequest, live: LiveSwapQuote, cached: PriceQuote) -> None:
        quote = live.quote
        if order.reduce_only:
            adverse, limit = quote.price_impact_pct, self._settings.emergency_slippage_pct
        else:
            buy = order.side == "buy"
            price = (
                quote.in_amount / quote.out_amount if buy else quote.out_amount / quote.in_amount
            )
            sign = 1 if buy else -1
            deviation = max(_ZERO, (price - cached.mid) * sign / cached.mid * _HUNDRED)
            adverse = max(quote.price_impact_pct, deviation)
            limit = Decimal(self._settings.slippage_bps) / _HUNDRED
        if adverse > limit:
            raise _RejectedError(f"price impact {adverse:.4f}% exceeds the {limit}% limit")

    # --- tanda tangan, kirim, konfirmasi ---------------------------------------------------

    def _signed(self, plan: _Plan) -> tuple[BuiltSwap, str]:
        try:
            built = self._builder.build(plan.quote.raw, self.wallet)
        except MarketDataError as exc:  # slot jalur order habis: tidak ada swap
            raise VenueBackoffError(f"Jupiter swap not built: {exc}") from None
        except VenueBackoffError:
            raise
        except VenueError as exc:
            raise _RejectedError(f"Jupiter swap not built: {exc}") from None
        self._check_last_valid(built)
        order = plan.order
        context = SignContext("swap", order.input_mint, order.output_mint, order.in_units,
                              order.min_out_units)  # fmt: skip
        try:
            signed = self._signer.sign(built.transaction, context)
        except SignerRejectedError as exc:
            raise _RejectedError(f"signer rejected the swap: {exc.reason}") from None
        except SignerUnavailableError as exc:
            raise VenueBackoffError(f"signer unavailable; nothing was sent: {exc}") from None
        try:
            signature_of(signed)
            blockhash_of(signed)
        except ValueError as exc:
            raise _RejectedError(f"signer returned an unusable transaction: {exc}") from None
        return built, signed

    def _check_last_valid(self, built: BuiltSwap) -> None:
        """lastValidBlockHeight dari Jupiter menentukan kapan EXPIRED boleh diputuskan: nilai
        yang terlalu tinggi menahan konfirmasi, yang sudah lewat pasti basi (review M2)."""
        height = self._rpc.block_height()
        last_valid = built.last_valid_block_height
        if not height < last_valid <= height + self._settings.max_valid_blocks:
            raise _RejectedError(f"implausible lastValidBlockHeight {last_valid} at block height"
                                 f" {height}")  # fmt: skip

    def _send_and_confirm(self, row: SwapRow, signed: str) -> SwapRow:
        try:
            self._rpc.send_transaction(signed)
        except SendRejectedError as exc:
            if exc.safe_to_rebuild:
                return self._store.finish(row, "rejected", reason=str(exc))
            # Node menolak di preflight: menunggu confirm_timeout tidak berguna. Satu pengamatan,
            # lalu tetap pending sampai blockhash kedaluwarsa (tidak ada swap kedua).
            return self._confirm(self._rejected_send(row, exc), timedelta(0))
        except SendUncertainError as exc:
            _log.warning("send of %s uncertain: %s", row.signature, exc)
        return self._confirm(row, self._settings.confirm_timeout)

    def _rejected_send(self, row: SwapRow, exc: SendRejectedError) -> SwapRow:
        _log.warning("send of %s rejected without proof it never lands: %s", row.signature,
                     exc.reason)  # fmt: skip
        noted = self._store.note(row, f"send rejected ({exc.reason}); no new swap until its"
                                      " blockhash expires")  # fmt: skip
        if exc.reason == "insufficient_funds":
            self._alert(f"funds:{row.signature}", (
                f"{self.name}: swap {row.client_order_id} ({row.signature}) was refused by the RPC"
                " preflight: insufficient_funds (not enough SOL for the network fee/rent, or not"
                " enough of the input token): this call did not broadcast; the order stays"
                " pending until the blockhash expires (~1-2 min) and then ends EXPIRED, with no"
                " second swap meanwhile. Check balances and fund the wallet before trading again"
            ))  # fmt: skip
        return noted

    def _confirm(self, row: SwapRow, timeout: timedelta) -> SwapRow:
        signature, blockhash, last_valid = _identity(row)
        outcome = await_confirmation(
            self._rpc, signature, last_valid, timeout=timeout,
            poll_interval=self._settings.poll_interval, blockhash=blockhash,
            expiry=self._settings.expiry,
        )  # fmt: skip
        return self._apply(row, outcome)

    def _apply(self, row: SwapRow, outcome: Confirmation) -> SwapRow:
        if outcome.kind is ConfirmationKind.EXPIRED:
            reason = "blockhash expired; never landed"
            return self._store.finish(row, "expired", reason=f"{row.reason}; {reason}".lstrip("; "))
        if outcome.kind is ConfirmationKind.FAILED:
            return self._finish_failed(row, str(outcome.reason))
        if outcome.kind is ConfirmationKind.CONFIRMED:
            return self._record_fill(row)
        return row  # UNKNOWN: tetap pending, ditanyakan lagi lewat get_order

    def _settle_quick(self, row: SwapRow) -> SwapRow:
        """Satu pengamatan tanpa menunggu; tunggu singkat hanya bila sudah lewat batas expiry."""
        if row.status != "pending":
            return row
        try:
            settled = self._confirm(row, timedelta(0))
            if settled.status == "pending" and self._past_expiry(row):
                polls = self._settings.expiry.polls
                settled = self._confirm(row, self._settings.poll_interval * polls)
        except Exception as exc:
            _log.warning("status of swap %s unavailable: %s", row.signature, exc)
            settled = row
        if settled.status == "pending":
            self._alert_if_stuck(settled)
        return self._track(settled)

    def _alert_if_stuck(self, row: SwapRow) -> None:
        age = self._clock() - row.created_at
        if age >= self._settings.stuck_alert_after:
            minutes = int(age.total_seconds() // 60)
            self._alert(f"stuck:{row.signature}", (
                f"{self.name}: swap {row.client_order_id} ({row.signature}) still unconfirmed"
                f" after {minutes} min; new swaps are blocked. Check it, then `taos dex resolve`"
            ))  # fmt: skip

    def _past_expiry(self, row: SwapRow) -> bool:
        _signature, _blockhash, last_valid = _identity(row)
        height = self._rpc.block_height("finalized")
        return height - last_valid >= self._settings.expiry.margin_blocks

    # --- fill dari saldo transaksi ---------------------------------------------------------

    def _record_fill(self, row: SwapRow) -> SwapRow:
        signature, _blockhash, _last_valid = _identity(row)
        tx = self._rpc.get_transaction(signature)
        if tx is None:
            return row  # status sudah ada, transaksi belum terbaca: coba lagi nanti
        order = row.order
        try:
            mints = (order.input_mint, order.output_mint)
            changes = fills_from_transaction(tx, self.wallet, mints, signature=signature)
            if changes.failed:
                return self._finish_failed(row, str(changes.err), changes)
            amounts = changes.swap(order.input_mint, order.output_mint)
        except (VenueError, ValueError) as exc:
            # Transaksi sudah mendarat tetapi saldonya tidak terbaca sebagai swap: jangan pernah
            # menebak dari quote. Tetap pending (memblokir swap baru) sampai operator memeriksa.
            self._alert(f"unreadable:{signature}", (
                f"{self.name}: swap {row.client_order_id} ({signature}) landed but its fill is"
                f" unreadable ({exc}); new swaps are blocked. Check it, then `taos dex resolve`"
            ))  # fmt: skip
            return row
        if order.side == "buy":
            qty, value = amounts.output_received, amounts.input_spent
        else:
            qty, value = amounts.input_spent, amounts.output_received
        lamports = changes.fee_lamports if changes.fee_payer_is_owner else 0
        price = (value / qty).quantize(PRICE_STEP)
        fee = self._fee(order.symbol, max(lamports + changes.rent_lamports, 0))
        if fee is None:
            return row  # fee tak bisa dinilai: fill ditunda (fail-closed), dicoba lagi nanti
        fill = SwapFill(qty, price, fee[0], fee[1], changes.slot)
        return self._store.finish(row, "confirmed", fill=fill)

    def _finish_failed(
        self, row: SwapRow, err: str, changes: TxBalanceChanges | None = None
    ) -> SwapRow:
        """FAILED: swap tidak terjadi, tetapi fee jaringan terbakar (B56). Lamport dari meta
        dicatat di baris dan dibukukan OMS lewat `fetch_tx_fees`; gagal membacanya tidak menahan
        status gagal (transaksi ini sudah mendarat dengan error, tidak akan mendarat lagi):
        fee itu dibaca ulang tiap sinkron dan OMS menahannya tertunda, bukan nol."""
        lamports = self._failed_lamports(row, changes)
        fee = None if lamports is None else self._fees.stored_fee(lamports)
        note = "" if fee is not None else "; fee unread (retried, booked once read)"
        done = self._store.finish(row, "failed", reason=f"failed on-chain: {err}{note}", fee=fee,
                                  fee_lamports=lamports)  # fmt: skip
        if fee is not None:
            _log.warning("swap %s (%s) failed on-chain; network fee %s %s burned (booked in the"
                         " journal PnL by the OMS)", row.client_order_id, row.signature,
                         fee.amount, fee.asset)  # fmt: skip
        return done

    def _failed_lamports(self, row: SwapRow, changes: TxBalanceChanges | None) -> int | None:
        try:
            if changes is not None:
                return owner_fee_lamports(changes)
            return read_fee_lamports(self._rpc, self.wallet, row)
        except Exception as exc:
            _log.warning("fee of failed swap %s (%s) unread for now: %s",
                         row.client_order_id, row.signature, exc)  # fmt: skip
            return None

    def _sol_symbol(self) -> str:
        for symbol, token in self._source.tokens.items():
            if token.mint == NATIVE_SOL_MINT:
                return symbol
        return "SOL"

    def _fee(self, symbol: str, lamports: int) -> tuple[Decimal, str] | None:
        """Fee jaringan + sewa. Base SOL: dalam SOL (OMS mengurangkannya dari posisi beli dan
        menilainya di harga fill). Base lain: dikonversi ke token quote dengan harga SOL acuan,
        dibulatkan ke atas (review #130 M3)."""
        base, quote_token = self._source.pair(symbol)
        sol = from_units(lamports, SOL_DECIMALS)
        if base.mint == NATIVE_SOL_MINT:
            return sol, base.symbol
        try:
            sol_price = self._source.sol_price()
        except Exception as exc:
            _log.warning("SOL price for the %s fee unavailable: %s", symbol, exc)
            return None
        value = (sol * sol_price).quantize(quote_token.step, rounding=ROUND_CEILING)
        return value, quote_token.symbol

    def _fill(self, row: SwapRow) -> Fill:
        signature, _blockhash, _last_valid = _identity(row)
        fill, at = row.fill, row.settled_at
        if fill is None or at is None:
            raise VenueError(f"swap {signature} has no recorded fill", transient=False)
        return Fill(self.name, signature, row.client_order_id, row.order.symbol,
                    row.order.side, fill.qty, fill.price, fill.fee, fill.fee_asset,
                    at)  # fmt: skip


# --- fungsi bantu --------------------------------------------------------------------------


def _identity(row: SwapRow) -> tuple[str, str, int]:
    """Signature, blockhash, lastValidBlockHeight baris yang sudah dikirim (bukan penolakan)."""
    if row.signature is None or row.blockhash is None or row.last_valid_block_height is None:
        raise VenueError(f"swap {row.client_order_id} was never sent", transient=False)
    return row.signature, row.blockhash, row.last_valid_block_height


def _unplanned(order: OrderRequest) -> SwapOrder:
    return SwapOrder(order.client_order_id, order.symbol, order.side, order.qty, "", "", 0, 0)


_STATUS: dict[str, OrderStatus] = {
    "pending": "SUBMITTED",
    "confirmed": "FILLED",
    "failed": "EXPIRED",
    "expired": "EXPIRED",
    "rejected": "VENUE_REJECTED",
}


def _status(row: SwapRow) -> OrderStatus:
    return _STATUS[row.status]


def _venue_order(row: SwapRow) -> VenueOrder:
    filled = row.fill.qty if row.fill is not None else _ZERO
    return VenueOrder(row.client_order_id, row.signature or "", row.order.symbol, row.order.side,
                      "market", row.order.qty, filled, _status(row))  # fmt: skip


def _ack(row: SwapRow) -> VenueAck:
    accepted = row.status in {"pending", "confirmed"}
    return VenueAck(row.client_order_id, accepted, _status(row), row.signature, row.reason)
