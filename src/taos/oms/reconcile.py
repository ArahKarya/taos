"""Rekonsiliasi OMS dengan venue (FR-OMS-03, S6).

1. Order SUBMITTING (status tidak pasti setelah crash/timeout) dicek ke venue lewat client_order_id:
   ada -> diadopsi; tidak ada -> EXPIRED. Tidak pernah dikirim ulang secara buta.
2. Fill disinkronkan.
3. Saldo base asset di venue dibandingkan dengan posisi tercatat. Selisih di bawah minimum venue
   adalah dust; selisih lain membuat venue tidak sehat (R5 menolak order pembuka).
4. Order terbuka di venue dibandingkan dengan journal (F3-3): order ber-awalan TAOS yang tidak
   dikenal journal, dan order aktif di journal yang tidak terbuka di venue, adalah mismatch. Tidak
   ada yang diadopsi diam-diam. Order manual operator (tanpa awalan TAOS) hanya dicatat di log:
   koinnya milik operator (B22), dan fill-nya tetap tertangkap oleh perbandingan saldo.

`ReconcileLoop` menjalankan semua ini tiap 60 detik di runtime.
"""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from taos.domain.rounding import floor_to_step
from taos.domain.types import MarketRules, VenueOrder
from taos.oms.ids import profile_prefix
from taos.oms.oms import SYSTEM_ACTOR, Oms
from taos.oms.periodic import Periodic, utcnow
from taos.oms.reconcile_kill import RECONCILE_KILL_AFTER_S, enforce_reconcile_timeout
from taos.oms.state_machine import ACTIVE
from taos.venues.base import PerpVenue, VenueError

_log = logging.getLogger("taos.oms")
ReconcileStatus = Literal["ok", "dust_only", "mismatch", "error"]
RECONCILE_INTERVAL_S = 60
# R5 menolak bila rekonsiliasi terakhir lebih tua dari ini (loop mati/macet, review #64).
RECONCILE_MAX_AGE_S = 3 * RECONCILE_INTERVAL_S
TAOS_ORDER_PREFIX = "taos-"


def reconcile(oms: Oms) -> ReconcileStatus:
    # Lock profil: guardian dan submit tidak boleh berjalan di tengah rekonsiliasi.
    with oms.lock:
        return _reconcile(oms)


def _reconcile(oms: Oms) -> ReconcileStatus:
    venue = oms.venue
    try:
        _resolve_submitting(oms)
        # Diambil SEBELUM sync: order yang terisi di sela dua panggilan ini diselesaikan oleh sync,
        # dan order yang dipasang selama sync (stop baru) tidak ada di `before`.
        before = {r.client_order_id for r in oms.journal.active_orders(venue.name)}
        venue_open = oms.venue.open_orders()
        oms.sync()
        _ensure_baseline(oms)
        diffs, dust = _compare(oms)
        diffs.extend(_compare_orders(oms, before, venue_open))
    except Exception as exc:
        _log.exception("reconciliation failed")
        oms.journal.record_reconciliation(venue.name, "error", [{"error": type(exc).__name__}], [])
        return "error"
    status: ReconcileStatus = "mismatch" if diffs else ("dust_only" if dust else "ok")
    oms.journal.record_reconciliation(venue.name, status, diffs, dust)
    if status == "mismatch":
        _log.error("reconciliation mismatch on %s: %s", venue.name, diffs)
    return status


def _resolve_submitting(oms: Oms) -> None:
    oms.resolve_uncertain(oms.venue.name)


def _ensure_baseline(oms: Oms) -> None:
    """Keputusan B22: saldo akun live sebelum TAOS dicatat sekali sebagai milik operator.

    Hanya untuk journal yang belum pernah men-trade di venue ini; jika sudah ada riwayat tanpa
    baseline, selisihnya dilaporkan sebagai mismatch sampai operator menerimanya.
    """
    name = oms.venue.name
    if oms.builder.venue_kind != "ccxt" or oms.journal.external_balances(name) is not None:
        return
    if oms.journal.has_trading_history(name):
        return
    held = {asset: b.total for asset, b in oms.venue.balances().items()}
    # Modal TAOS (equity_allocation, dalam mata uang dasar) BUKAN milik operator.
    quote, allocation = oms.builder.allocation
    available = held.get(quote, Decimal(0))
    if available < allocation:
        _log.warning("%s holds %s %s, less than equity_allocation %s", name, available, quote,
                     allocation)  # fmt: skip
    held[quote] = max(available - allocation, Decimal(0))
    oms.journal.set_external_balances(
        name, held, note=f"first start; TAOS keeps {allocation} {quote}"
    )
    _log.info("recorded %d existing assets on %s as operator-owned", len(held), name)


def _compare(oms: Oms) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    if isinstance(oms.venue, PerpVenue):
        return _compare_perps(oms, oms.venue), []
    balances = oms.venue.balances()
    external = oms.journal.external_balances(oms.venue.name) or {}
    diffs: list[dict[str, str]] = []
    dust: list[dict[str, str]] = []
    for symbol in oms.builder.symbols():
        rules = oms.venue.market_rules(symbol)
        position = oms.journal.position(oms.venue.name, symbol)
        # Dust yang dicatat OMS sendiri memang tertinggal di venue.
        recorded = (position.qty if position else Decimal(0)) + oms.journal.dust_qty(
            oms.venue.name, symbol
        )
        balance = balances.get(rules.base)
        # Saldo milik operator (baseline B22) tidak pernah dianggap posisi TAOS.
        held = (balance.total if balance else Decimal(0)) - external.get(rules.base, Decimal(0))
        delta = held - recorded
        if delta == 0:
            continue
        row = {"symbol": symbol, "venue_qty": str(held), "recorded_qty": str(recorded)}
        (dust if _is_dust(abs(delta), rules, oms, symbol) else diffs).append(row)
    return diffs, dust


def _is_dust(delta: Decimal, rules: MarketRules, oms: Oms, symbol: str) -> bool:
    quote = oms.builder.market_quote(symbol)
    if quote is None:
        return False  # tanpa harga, selisih tidak bisa dinilai kecil: anggap mismatch
    price = quote.mid
    tradable = floor_to_step(delta, rules.lot_size)
    return tradable < rules.min_qty or delta * price < rules.min_notional


def _compare_orders(
    oms: Oms, before: set[str], venue_open: tuple[VenueOrder, ...]
) -> list[dict[str, str]]:
    symbols = set(oms.builder.symbols())
    diffs: list[dict[str, str]] = []
    open_ids = {o.client_order_id for o in venue_open}
    for order in venue_open:
        if order.symbol in symbols:
            diff = _check_open_order(oms, order)
            if diff is not None:
                diffs.append(diff)
    after = {r.client_order_id: r for r in oms.journal.active_orders(oms.venue.name)}
    for cid in sorted((before & after.keys()) - open_ids):
        record = after[cid]
        issue = f"{record.status} in the journal but not open at venue"
        diffs.append({"symbol": record.symbol, "client_order_id": cid, "issue": issue})
    return diffs


def _check_open_order(oms: Oms, order: VenueOrder) -> dict[str, str] | None:
    cid = order.client_order_id
    record = oms.journal.order_by_client_id(cid)
    if record is None:
        if not cid.startswith(TAOS_ORDER_PREFIX):
            _log.warning("operator order %s on %s is not managed by TAOS", cid, order.symbol)
            return None
        return {"symbol": order.symbol, "client_order_id": cid,
                "issue": "open at venue but not in the journal"}  # fmt: skip
    if record.status == "SUBMITTING":
        # Status belum pasti (venue tak bisa ditanya): tidak pernah 'ok' (review #64, M3).
        return {"symbol": order.symbol, "client_order_id": cid,
                "issue": "SUBMITTING in the journal (unresolved) but open at venue"}  # fmt: skip
    if record.status in ACTIVE or not _still_open(oms, cid):
        return None  # daftar order terbuka bisa basi: order yang baru terisi sudah tidak terbuka
    # Journal menganggap order ini selesai, tetapi masih hidup di venue (mis. kirim timeout lalu
    # mendarat terlambat). Milik profil ini: dibatalkan agar tidak terisi tanpa tercatat.
    issue = f"open at venue but {record.status} in the journal"
    if cid.startswith(profile_prefix(oms.profile)):
        issue += "; " + _cancel_stray(oms, cid)
    return {"symbol": order.symbol, "client_order_id": cid, "issue": issue}


def _still_open(oms: Oms, cid: str) -> bool:
    try:
        current = oms.venue.get_order(cid)
    except VenueError:
        return True  # tak bisa dipastikan: anggap masih terbuka (fail-closed)
    return current is not None and current.status in ACTIVE


def _cancel_stray(oms: Oms, cid: str) -> str:
    try:
        ack = oms.cancel(cid)
    except VenueError as exc:
        _log.error("cancelling stray order %s failed: %s", cid, exc)
        return "cancel failed"
    _log.error("cancelled stray order %s (%s)", cid, ack.status)
    return "cancelled" if ack.accepted else f"cancel {ack.status}"


class ReconcileLoop(Periodic):
    """Rekonsiliasi berkala (F3-3); hasilnya dibaca R5 lewat journal.

    Mismatch yang tidak selesai dalam `kill_after_s` mengaktifkan kill switch (PRD 8.3 butir 4).
    """

    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        oms: Oms,
        *,
        interval_s: int = RECONCILE_INTERVAL_S,
        clock: Callable[[], datetime] = utcnow,
        run: Callable[[Oms], ReconcileStatus] = reconcile,
        check_interval_s: int = 1,
        kill_after_s: int = RECONCILE_KILL_AFTER_S,
    ) -> None:
        super().__init__(
            "taos-reconcile", interval_s=interval_s, clock=clock, check_interval_s=check_interval_s
        )
        self._oms = oms
        self._run_once = run
        self._kill_after = timedelta(seconds=kill_after_s)

    @property
    def kill_after(self) -> timedelta:
        return self._kill_after

    def tick(self) -> ReconcileStatus | None:
        if not self._due():
            return None
        status = self._run_once(self._oms)
        # `error` ikut dinilai (review B15 L2): episode yang terbuka tetap berumur walaupun
        # rekonsiliasi gagal terus. `ok`/`dust_only` sudah menutupnya, jadi tidak perlu dinilai.
        if status in {"mismatch", "error"}:
            self._enforce_timeout()
        return status

    def _enforce_timeout(self) -> None:
        oms = self._oms
        try:
            with oms.lock:
                enforce_reconcile_timeout(
                    oms.journal, oms.killswitch, venue=oms.venue.name, now=self._clock(),
                    kill_after=self._kill_after, actor=SYSTEM_ACTOR,
                )  # fmt: skip
        except Exception:
            # Order pembuka tetap ditolak R5 selama mismatch: kegagalan di sini aman.
            _log.exception("reconcile timeout check failed")


def _compare_perps(oms: Oms, venue: PerpVenue) -> list[dict[str, str]]:
    """Perps (F6): posisi bertanda journal vs posisi venue (tidak ada saldo base perps)."""
    held = venue.perp_positions()
    diffs: list[dict[str, str]] = []
    for symbol in oms.builder.symbols():
        position = oms.journal.position(oms.venue.name, symbol)
        recorded = position.qty if position else Decimal(0)
        actual = held[symbol].qty if symbol in held else Decimal(0)
        if actual != recorded:
            diffs.append(
                {"symbol": symbol, "venue_qty": str(actual), "recorded_qty": str(recorded)}
            )
    return diffs
