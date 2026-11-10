"""OMS (FR-OMS-01..07): satu-satunya jalur dari intent ke venue.

`submit`: lock profil -> snapshot -> Risk Engine -> catat intent + keputusan -> APPROVED ->
SUBMITTING (dicatat sebelum dikirim) -> `Venue.place`. Fill disinkronkan ke posisi; setiap fill
entry diikuti stop proteksi (native atau stop guardian). Kegagalan saat mengirim membuat order
tetap SUBMITTING sampai rekonsiliasi memastikan nasibnya; order tidak pernah dikirim ulang buta.
"""

import logging
import sqlite3
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from taos.domain.rounding import floor_to_step, round_price
from taos.domain.types import (
    Fill,
    MarketRules,
    OrderIntent,
    OrderRole,
    OrderStatus,
    Origin,
    Position,
    VenueAck,
)
from taos.oms.ids import client_order_id
from taos.oms.journal import WIB, OmsJournal, OrderRecord
from taos.oms.loss_limits import enforce_loss_limits
from taos.oms.positions import apply_fill, closable_qty
from taos.oms.snapshot_builder import SnapshotBuilder
from taos.oms.state_machine import ACTIVE, TERMINAL, IllegalTransitionError, path_to
from taos.risk.breakers import PolicyRejectionBreaker, VenueErrorBreaker
from taos.risk.checks import CheckContext, CheckResult, classify
from taos.risk.engine import RiskDecision, RiskEngine
from taos.risk.killswitch import KillSwitchStore
from taos.risk.snapshot import RiskLimits, RiskSnapshot
from taos.venues.base import (
    OrderRequest,
    PartialFillsError,
    Venue,
    VenueBackoffError,
    VenueError,
)

_log = logging.getLogger("taos.oms")
_ZERO = Decimal(0)
STOP_RETRIES = 3
FILL_LOOKBACK = timedelta(seconds=5)
# Snapshot PnL lebih tua dari ini dicatat ulang sebelum evaluasi (PnlRecorder: tiap 60 detik).
PNL_STALE_AFTER = timedelta(minutes=3)
# Dust hanya digabung bila nilainya <= faktor ini x max(min_notional, satu lot) (#50).
MAX_DUST_MERGE_FACTOR = Decimal(2)
SYSTEM_ACTOR = "system"


@dataclass(frozen=True)
class MoveStopResult:
    ok: bool
    reason: str
    old_stop: Decimal | None = None
    new_stop: Decimal | None = None


@dataclass(frozen=True)
class SubmitResult:
    decision: RiskDecision
    order_id: str | None = None
    client_order_id: str | None = None
    status: OrderStatus | None = None
    reason: str = ""

    @property
    def accepted(self) -> bool:
        """Venue sudah pasti menerima order. SUBMITTING (tidak pasti) tidak dihitung diterima."""
        return self.status in {"SUBMITTED", "PARTIALLY_FILLED", "FILLED"}


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Oms:
    def __init__(  # noqa: PLR0913 - titik perakitan dependensi OMS
        self,
        *,
        profile: str,
        venue: Venue,
        engine: RiskEngine,
        journal: OmsJournal,
        builder: SnapshotBuilder,
        killswitch: KillSwitchStore,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.profile = profile
        self.venue = venue
        self.journal = journal
        self.builder = builder
        self.killswitch = killswitch
        self._engine = engine
        self._strategy_engines: dict[str, RiskEngine] = {}
        self._clock = clock
        # RLock: proteksi stop memanggil submit dari dalam sync, di thread yang sama.
        self._lock = threading.RLock()
        self._cooldown_until: datetime | None = None
        self._policy_breaker = PolicyRejectionBreaker()
        self._venue_breaker = VenueErrorBreaker()
        self._protecting = False
        # Kapan terakhir setiap order terlihat aktif di venue (stop yang tak terverifikasi
        # terlalu lama dianggap tidak ada oleh stop guardian).
        self._verified_at: dict[str, datetime] = {}
        # Penarikan fill terakhir gagal: quick_sync memaksa sync penuh sampai berhasil (#64 N1).
        self._fills_pending = True

    @property
    def lock(self) -> threading.RLock:
        """Lock profil: semua akses ke journal dan venue lewat lock ini (satu penulis).

        Jangan pernah memegangnya selama panggilan model (`run_turn`, review): pencatat biaya LLM
        mengambil lock ini dari thread model, sehingga itu akan deadlock (review #51).
        """
        return self._lock

    # --- submit ----------------------------------------------------------------------------

    def submit(self, intent: OrderIntent, *, role: OrderRole | None = None) -> SubmitResult:
        role = role or _default_role(intent)
        with self._lock:
            decision, snapshot = self._evaluate(intent)
            order_id, cid = self._record(intent, decision, snapshot, role)
            self._after_decision(decision, self._clock())
            if order_id is None or cid is None:
                return SubmitResult(decision, reason=decision.reason)
            status = self._send(order_id, cid, intent)
            self.sync()
            current = self.journal.order(order_id)
            final = current.status if current else status
            return SubmitResult(decision, order_id, cid, final, decision.reason)

    def register_strategy(self, strategy_id: str, overrides: Mapping[str, Decimal]) -> None:
        """Intent strategi ini dievaluasi dengan batas yang diperketat `risk_overrides`.

        `tightened` menolak override yang melonggarkan, jadi engine strategi selalu sama ketat
        atau lebih ketat dari engine profil.
        """
        limits = self._engine.limits.tightened(overrides)
        engine_hash = f"{self._engine.config_hash}+{strategy_id}"
        with self._lock:
            self._strategy_engines[strategy_id] = RiskEngine(limits, config_hash=engine_hash)

    def limits_for(self, strategy_id: str) -> RiskLimits:
        return self._strategy_engines.get(strategy_id, self._engine).limits

    def _engine_for(self, intent: OrderIntent) -> RiskEngine:
        return self._strategy_engines.get(intent.strategy_id, self._engine)

    def _evaluate(self, intent: OrderIntent) -> tuple[RiskDecision, RiskSnapshot | None]:
        # Jaring pengaman terakhir: snapshot atau engine yang error berarti intent ditolak.
        self._ensure_day_snapshot()
        try:
            snapshot = self.builder.build(cooldown_until=self._cooldown_until)
        except Exception as exc:
            _log.exception("building risk snapshot failed")
            return _rejected(intent, f"snapshot error: {type(exc).__name__}"), None
        try:
            return self._engine_for(intent).evaluate(intent, snapshot), snapshot
        except Exception as exc:
            _log.exception("risk engine failed")
            return _rejected(intent, f"risk engine error: {type(exc).__name__}"), snapshot

    def _record(
        self,
        intent: OrderIntent,
        decision: RiskDecision,
        snapshot: RiskSnapshot | None,
        role: OrderRole,
    ) -> tuple[str | None, str | None]:
        with self.journal.transaction() as conn:
            self.journal.record_intent(conn, intent)
            self.journal.record_decision(conn, intent.intent_id, decision)
            if not decision.approved or snapshot is None:
                return None, None
            cid = client_order_id(self.profile, intent.intent_id, role)
            order_id = self.journal.insert_order(
                conn,
                intent,
                client_order_id=cid,
                role=role,
                price_ref=_reference_price(intent, snapshot, self._engine),
            )
            self.journal.transition(conn, order_id, "APPROVED")
            # Dicatat sebelum request dikirim (FR-OMS-02): restart bisa memeriksa ke venue.
            self.journal.transition(conn, order_id, "SUBMITTING")
        return order_id, cid

    def _send(self, order_id: str, cid: str, intent: OrderIntent) -> OrderStatus:
        request = OrderRequest(
            client_order_id=cid,
            symbol=intent.symbol,
            side=intent.side,
            type=intent.type,
            qty=intent.qty,
            limit_price=intent.limit_price,
            trigger_price=intent.trigger_price,
            reduce_only=intent.reduce_only,
        )
        try:
            ack = self.venue.place(request)
        except VenueError as exc:
            return self._send_failed(order_id, cid, exc)
        except Exception as exc:
            # Error tak terduga dari venue (mis. data pasar putus): perlakukan sebagai tidak pasti,
            # jangan biarkan exception lolos ke pemanggil (kill/panic, guardian).
            _log.exception("venue raised unexpectedly while placing %s", cid)
            return self._send_failed(order_id, cid, VenueError(type(exc).__name__, transient=True))
        self._venue_breaker.record_success(self.venue.name)
        return self._apply_ack(order_id, ack)

    def _send_failed(self, order_id: str, cid: str, exc: VenueError) -> OrderStatus:
        _log.warning("placing order %s failed: %s", order_id, exc)
        if isinstance(exc, VenueBackoffError):
            # Ditahan sebelum terkirim: pasti tidak ada di venue, bukan error venue (#64 N2).
            with self.journal.transaction() as conn:
                self.journal.transition(conn, order_id, "VENUE_REJECTED", {"error": str(exc)})
            return "VENUE_REJECTED"
        if self._venue_breaker.record_error(self.venue.name):
            self._kill_venue("breaker:venue_errors")
        if not exc.transient:
            with self.journal.transaction() as conn:
                self.journal.transition(conn, order_id, "VENUE_REJECTED", {"error": str(exc)})
            return "VENUE_REJECTED"
        # Tidak diketahui apakah order sampai. Tanyakan ke venue lewat client_order_id; jangan
        # pernah kirim ulang secara buta (FR-OMS-02). Jika venue juga tak bisa ditanya, order tetap
        # SUBMITTING sampai rekonsiliasi.
        try:
            found = self.venue.get_order(cid)
        except VenueError:
            return "SUBMITTING"
        target: OrderStatus = "SUBMITTED" if found is not None else "EXPIRED"
        reason = (
            "adopted after send error" if found else "not at venue after send error; not resent"
        )
        with self.journal.transaction() as conn:
            self.journal.transition(conn, order_id, target, {"error": str(exc), "lookup": reason})
        return target

    def verified_at(self, client_order_id: str) -> datetime | None:
        """Waktu terakhir order ini terkonfirmasi aktif di venue."""
        return self._verified_at.get(client_order_id)

    def _apply_ack(self, order_id: str, ack: VenueAck) -> OrderStatus:
        target: OrderStatus = "SUBMITTED" if ack.accepted else "VENUE_REJECTED"
        if ack.accepted:
            self._verified_at[ack.client_order_id] = self._clock()
        with self.journal.transaction() as conn:
            if ack.venue_order_id:
                self.journal.set_venue_order_id(conn, order_id, ack.venue_order_id)
            self.journal.transition(conn, order_id, target, {"reason": ack.reason})
        return target

    def _after_decision(self, decision: RiskDecision, now: datetime) -> None:
        for trigger in decision.kill_triggers:
            if self.killswitch.state().global_mode is None:
                self.killswitch.activate(mode="kill", trigger=trigger, actor=SYSTEM_ACTOR)
        if decision.approved:
            return
        if decision.cooldown:
            seconds = self._engine.limits.config.transient_cooldown_s
            self._cooldown_until = now + timedelta(seconds=seconds)
        tripped = decision.failure_category == "policy" and self._policy_breaker.record(now)
        if tripped and self.killswitch.state().global_mode is None:
            self.killswitch.activate(mode="kill", trigger="breaker:policy", actor=SYSTEM_ACTOR)

    def _kill_venue(self, trigger: str) -> None:
        if self.killswitch.state().venues.get(self.venue.name) is None:
            self.killswitch.activate(
                mode="kill", trigger=trigger, actor=SYSTEM_ACTOR, venue=self.venue.name
            )

    # --- cancel dan penutupan --------------------------------------------------------------

    def cancel(self, cid: str) -> VenueAck:
        """Cancel selalu diizinkan, juga saat kill switch aktif (mengurangi risiko)."""
        with self._lock:
            record = self.journal.order_by_client_id(cid)
            ack = self.venue.cancel(cid)
            if record is None or record.status not in ACTIVE:
                return ack
            if ack.accepted:
                self._move(record, "CANCELLED", {"by": "oms.cancel"})
            elif ack.status in TERMINAL:
                # Venue sudah menutup order ini (terisi/dibatalkan di luar OMS): samakan status.
                self._move(record, ack.status, {"by": "oms.cancel", "venue": ack.reason})
            return ack

    def cancel_reducing(self, venue: str, symbol: str) -> None:
        """Batalkan order pengurang aktif (mis. stop lama) agar penutupan baru tidak berlebih."""
        for record in self.journal.active_orders(venue):
            if record.symbol == symbol and record.reduce_only and record.status != "SUBMITTING":
                self.cancel(record.client_order_id)

    def close_position(
        self,
        venue: str,
        symbol: str,
        *,
        origin: Origin,
        reason: str,
        signal_id: str | None = None,
    ) -> SubmitResult | None:
        with self._lock:
            self.sync()  # status order dan saldo terkini sebelum menghitung qty
            position = self.journal.position(venue, symbol)
            if position is None or position.qty <= 0:
                return None
            if not self.venue.is_tradable(symbol):
                # Jangan batalkan stop yang masih bekerja jika penutupan tidak bisa dieksekusi.
                _log.error("cannot close %s now: venue not tradable; keeping its stop", symbol)
                return None
            self.cancel_reducing(venue, symbol)
            rules = self.venue.market_rules(symbol)
            qty = closable_qty(position, self._taos_free(rules.base), rules)
            if qty <= 0:
                return None
            intent = OrderIntent(
                venue=venue,
                symbol=symbol,
                side="sell",
                type="market",
                qty=qty,
                reduce_only=True,
                origin=origin,
                strategy_id=position.strategy_id or "",
                signal_id=signal_id,
                rationale=reason,
            )
            result = self.submit(intent, role="close")
            if not result.accepted:
                # Penutupan gagal setelah stop dibatalkan: pasang stop lagi (review silang B15).
                self.protect(venue, symbol)
            return result

    def reduce_position(
        self, venue: str, symbol: str, qty: Decimal, *, origin: Origin, reason: str
    ) -> SubmitResult | None:
        """Kurangi sebagian posisi: batalkan stop, jual, lalu stop dipasang ulang untuk sisanya."""
        with self._lock:
            self.sync()
            position = self.journal.position(venue, symbol)
            if position is None or position.qty <= 0:
                return None
            self.cancel_reducing(venue, symbol)
            rules = self.venue.market_rules(symbol)
            amount = floor_to_step(
                min(qty, closable_qty(position, self._taos_free(rules.base), rules)),
                rules.lot_size,
            )
            if amount <= 0:
                self.protect(venue, symbol)
                return None
            intent = OrderIntent(
                venue=venue,
                symbol=symbol,
                side="sell",
                type="market",
                qty=amount,
                reduce_only=True,
                origin=origin,
                strategy_id=position.strategy_id or "",
                rationale=reason,
            )
            result = self.submit(intent, role="close")
            self.protect(venue, symbol)  # sisa posisi mendapat stop dengan ukuran baru
            return result

    def move_stop(self, venue: str, symbol: str, new_stop: Decimal) -> MoveStopResult:
        """Geser stop posisi long. Hanya boleh mengetatkan (B9, FR-TOOL-06)."""
        with self._lock:
            position = self.journal.position(venue, symbol)
            if position is None or position.qty <= 0:
                return MoveStopResult(False, "no open position")
            rules = self.venue.market_rules(symbol)
            target = round_price(new_stop, rules.tick_size, side="sell")
            old = position.stop_price
            if old is not None and target <= old:
                return MoveStopResult(False, f"stop {target} would loosen the current {old}", old)
            quote = self.builder.market_quote(symbol)
            if quote is None or (self._clock() - quote.source_ts).total_seconds() > (
                self.builder.max_price_age_s
            ):
                # Bid basi bisa lebih tinggi dari pasar: stop baru langsung tersentuh (review B15).
                return MoveStopResult(False, "no fresh price; stop not moved", old)
            if target >= quote.bid:
                return MoveStopResult(False, "new stop must be below the bid (outside spread)", old)
            with self.journal.transaction() as conn:
                stop_id = self.journal.stop_order_id(venue, symbol)
                self.journal.save_position(
                    conn, replace(position, stop_price=target), stop_order_id=stop_id
                )
            if position.stop_mode != "guardian":
                # Stop native lama dibatalkan dan dipasang ulang di harga baru.
                self.protect(venue, symbol)
            return MoveStopResult(True, "moved", old, target)

    # --- sinkronisasi fill -----------------------------------------------------------------

    def sync(self) -> None:
        """Tarik fill baru, perbarui order dan posisi, lalu pasang stop untuk fill entry."""
        with self._lock:
            last = self.journal.last_fill_at(self.venue.name)
            since = (last - FILL_LOOKBACK) if last else datetime.fromtimestamp(0, tz=UTC)
            entries: set[str] = set()
            try:
                fills = self.venue.fetch_fills(since)
            except PartialFillsError as exc:
                # Yang terbaca diterapkan; sisanya dicoba lagi di putaran berikut (review #64).
                _log.warning("fetching fills partly failed: %s", exc)
                self._fills_pending = True
                fills = exc.fills
            except VenueError as exc:
                # Venue tak bisa dihubungi: state lokal dibiarkan; sync berikutnya mencoba lagi.
                _log.warning("fetching fills failed: %s", exc)
                self._fills_pending = True
                fills = ()
            else:
                self._fills_pending = False
            for fill in fills:
                record = self.journal.order_by_client_id(fill.client_order_id)
                if record is None:
                    _log.warning(
                        "fill %s for unknown order %s", fill.venue_fill_id, fill.client_order_id
                    )
                    continue
                if self._apply_fill(record, fill) and record.role == "entry":
                    entries.add(record.symbol)
            self._refresh_statuses()
            for symbol in sorted(entries):
                self.protect(self.venue.name, symbol)
            self._ensure_protection()

    def quick_sync(self) -> bool:
        """Putaran ringan loop sinkron (review #64, H1): verifikasi order aktif saja.

        Sync penuh (fill semua simbol) hanya bila ada perubahan di venue, order yang statusnya
        belum pasti, atau posisi yang stopnya perlu dipasang. Tanpa posisi dan order aktif: tidak
        ada panggilan venue sama sekali; rekonsiliasi 60 detik tetap menarik fill.
        """
        with self._lock:
            name = self.venue.name
            active = self.journal.active_orders(name)
            positions = [p for p in self.journal.positions() if p.venue == name and p.qty > 0]
            if not active and not positions and not self._fills_pending:
                return False
            changed = self._fills_pending or self._refresh_statuses()
            uncertain = any(r.status == "SUBMITTING" for r in active)
            if changed or uncertain or any(self._needs_stop(p) for p in positions):
                self.sync()
                return True
            return False

    def _needs_stop(self, position: Position) -> bool:
        if position.stop_mode == "guardian":
            return False
        return position.stop_mode is None or not self._stop_matches(position)

    def _ensure_protection(self) -> None:
        """Pasang ulang stop yang hilang atau tidak sesuai ukuran posisi (review silang B15).

        Menangani stop yang dibatalkan/kedaluwarsa di venue dan posisi yang mengecil karena
        penutupan parsial. Posisi yang sudah diserahkan ke stop guardian dibiarkan.
        """
        if self._protecting:
            return
        for position in self.journal.positions():
            if position.venue != self.venue.name or position.qty <= 0:
                continue
            if position.stop_mode == "guardian":
                continue
            if position.stop_mode is None or not self._stop_matches(position):
                self.protect(position.venue, position.symbol)

    def _stop_matches(self, position: Position) -> bool:
        stop_id = self.journal.stop_order_id(position.venue, position.symbol)
        record = self.journal.order(stop_id) if stop_id else None
        if record is None or record.status not in ACTIVE:
            return False
        rules = self.venue.market_rules(position.symbol)
        return record.remaining == floor_to_step(position.qty, rules.lot_size)

    def _apply_fill(self, record: OrderRecord, fill: Fill) -> bool:
        rules = self.venue.market_rules(record.symbol)
        # Saldo venue dibaca SEBELUM transaksi: tidak ada panggilan jaringan selama journal
        # terkunci (F3-3). Hanya entry beli yang mungkin menggabungkan dust.
        held = (
            self._base_total(rules.base) if fill.side == "buy" and record.role == "entry" else None
        )
        with self.journal.transaction() as conn:
            if not self.journal.record_fill(conn, record.id, fill):
                return False
            current = self.journal.position(record.venue, record.symbol)
            base = self._with_dust(conn, record, current, fill, rules=rules, held=held)
            update = apply_fill(base, fill, rules, venue=record.venue)
            position = update.position
            if record.role == "entry":
                position = _with_entry_stop(position, record)
                if position.strategy_id is None and record.strategy_id:
                    # Posisi milik strategi yang membukanya (FR-JRN-02, keluar oleh strategi itu).
                    position = replace(position, strategy_id=record.strategy_id)
            self.journal.update_fill_totals(
                conn, record.id, qty=fill.qty, net=update.net_qty, price=fill.price
            )
            self.journal.track_trade(conn, current, position, order_id=record.id, at=fill.at)
            stop_id = self.journal.stop_order_id(record.venue, record.symbol)
            self.journal.save_position(
                conn,
                position,
                dust_qty=update.dust_qty,
                dust_cost=update.dust_cost,
                stop_order_id=stop_id if position.qty > 0 else None,
            )
        return True

    def _taos_free(self, asset: str) -> Decimal:
        """Saldo bebas yang boleh dijual TAOS: saldo venue dikurangi baseline milik operator (B22).

        Penutupan, pengurangan, dan stop proteksi tidak pernah menjual koin operator, walau posisi
        di journal lebih besar dari koin TAOS yang benar-benar ada (review silang #62).
        """
        balance = self.venue.balances().get(asset)
        if balance is None:
            return _ZERO
        # min(bebas, total - baseline): koin operator yang terkunci di order operator sendiri
        # tidak membuat porsi TAOS tampak lebih kecil, dan sebaliknya.
        return max(min(balance.free, balance.total - self._external(asset)), _ZERO)

    def _external(self, asset: str) -> Decimal:
        return (self.journal.external_balances(self.venue.name) or {}).get(asset, _ZERO)

    def _with_dust(  # noqa: PLR0913 - rules dan held dibaca dari venue sebelum transaksi
        self,
        conn: sqlite3.Connection,
        record: OrderRecord,
        current: Position | None,
        fill: Fill,
        *,
        rules: MarketRules,
        held: Decimal | None,
    ) -> Position | None:
        """Entry saat flat menggabungkan dust ke posisi baru, dengan biaya asalnya (#50).

        Tanpa ini dust tertinggal setiap trade (fee beli dipotong dalam base asset, penjualan
        dibulatkan ke lot) dan menumpuk tanpa batas di luar stop proteksi. Batas (review B15):
        - hanya yang benar-benar ada di venue (dust yang sudah dikonversi/ditarik dibuang);
        - hanya bila nilainya kecil; dust besar (warisan) dibiarkan tercatat seperti sebelumnya,
          karena penggabungan melewati Risk Engine (R9/R10);
        - dust bisa berasal dari strategi lain; biayanya ikut, sehingga total PnL tetap kekal.
        """
        flat = current is None or current.qty <= 0
        if fill.side != "buy" or record.role != "entry" or not flat:
            return current
        if held is None:
            return current  # saldo tak terbaca: dust dibiarkan tercatat, dicoba entry berikutnya
        recorded = self.journal.dust_qty(record.venue, record.symbol)
        cap = max(rules.min_notional, rules.lot_size * fill.price) * MAX_DUST_MERGE_FACTOR
        if recorded <= 0 or recorded * fill.price > cap:
            return current
        dust, cost = self.journal.take_dust(conn, record.venue, record.symbol)
        # `held` termasuk fill ini (saldo dibaca setelah fill terjadi di venue).
        before_fill = held - (fill.qty - _base_fee(fill, rules.base))
        merged = min(dust, max(before_fill, _ZERO))
        if merged < dust:
            _log.warning(
                "dust %s for %s not at venue; dropped %s", dust, record.symbol, dust - merged
            )
        if merged <= 0:
            return current
        cost = (cost if cost > 0 else dust * fill.price) * merged / dust
        base = current or Position(record.venue, record.symbol, _ZERO, _ZERO)
        return replace(base, qty=merged, avg_entry=cost / merged)

    def _base_total(self, asset: str) -> Decimal | None:
        """Saldo base milik TAOS (tanpa baseline operator) untuk penggabungan dust; None bila
        saldo tak terbaca (berbeda dari nol: dust tidak boleh dibuang, review #64 L2)."""
        try:
            balance = self.venue.balances().get(asset)
        except VenueError:
            return None
        return max((balance.total if balance else _ZERO) - self._external(asset), _ZERO)

    def _refresh_statuses(self) -> bool:
        """Samakan status order aktif dengan venue; True bila venue melaporkan perubahan."""
        changed = False
        for record in self.journal.active_orders(self.venue.name):
            if record.status == "SUBMITTING":
                continue  # hanya rekonsiliasi yang boleh memutuskan order yang belum pasti
            try:
                venue_order = self.venue.get_order(record.client_order_id)
            except VenueError as exc:
                _log.warning("order status for %s unavailable: %s", record.client_order_id, exc)
                continue
            if venue_order is not None and venue_order.status in ACTIVE:
                self._verified_at[record.client_order_id] = self._clock()
            if venue_order is None:
                continue
            if venue_order.filled_qty != record.filled_qty:
                changed = True  # fill (juga parsial) yang belum ditarik
            if venue_order.status == record.status:
                continue
            changed = True
            self._move(record, venue_order.status, {"source": "venue"})
        return changed

    def _move(self, record: OrderRecord, target: OrderStatus, payload: dict[str, object]) -> None:
        try:
            steps = path_to(record.status, target)
        except IllegalTransitionError:
            _log.error("venue reports %s for order %s in %s", target, record.id, record.status)
            return
        with self.journal.transaction() as conn:
            for step in steps:
                self.journal.transition(conn, record.id, step, payload)

    # --- stop proteksi ---------------------------------------------------------------------

    def protect(self, venue: str, symbol: str) -> None:
        """Pastikan posisi punya stop aktif untuk seluruh qty (FR-OMS-05)."""
        with self._lock:
            if self._protecting:
                return
            self._protecting = True
            try:
                self._protect(venue, symbol)
            finally:
                self._protecting = False

    def _protect(self, venue: str, symbol: str) -> None:
        position = self.journal.position(venue, symbol)
        if position is None or position.qty <= 0:
            return
        if position.stop_price is None:
            self._emergency_close(position, "position has no stop price")
            return
        if not self.venue.capabilities().native_stop:
            if position.stop_mode != "guardian":
                self._register_guardian(position)
            return
        # Stop yang statusnya belum pasti diselesaikan dulu agar tidak ada stop ganda.
        self.resolve_uncertain(venue, symbol)
        self.cancel_reducing(venue, symbol)
        for attempt in range(1, STOP_RETRIES + 1):
            if self._place_native_stop(position):
                return
            _log.warning("protective stop for %s failed (attempt %d)", symbol, attempt)
        self._register_guardian(position)
        self._emergency_close(position, "protective stop could not be placed")

    def resolve_uncertain(self, venue: str, symbol: str | None = None) -> None:
        """Order SUBMITTING ditanyakan ke venue: ada -> diadopsi, tidak ada -> EXPIRED.

        Tidak pernah dikirim ulang (FR-OMS-02). Jika venue tak bisa ditanya, dibiarkan.
        """
        with self._lock:
            for record in self.journal.orders_with_status("SUBMITTING"):
                if record.venue != venue or (symbol is not None and record.symbol != symbol):
                    continue
                try:
                    found = self.venue.get_order(record.client_order_id)
                except VenueError as exc:
                    _log.warning("cannot resolve %s: %s", record.client_order_id, exc)
                    continue
                target: OrderStatus = "SUBMITTED" if found is not None else "EXPIRED"
                note = "adopted" if found is not None else "not found at venue; not resent"
                with self.journal.transaction() as conn:
                    self.journal.transition(conn, record.id, target, {"resolve": note})

    def _place_native_stop(self, position: Position) -> bool:
        assert position.stop_price is not None  # noqa: S101
        rules = self.venue.market_rules(position.symbol)
        qty = closable_qty(position, self._taos_free(rules.base), rules)
        if qty <= 0:
            return False
        intent = OrderIntent(
            venue=position.venue,
            symbol=position.symbol,
            side="sell",
            type="stop_market",
            qty=qty,
            trigger_price=round_price(position.stop_price, rules.tick_size, side="sell"),
            reduce_only=True,
            origin="guardian",
            strategy_id=position.strategy_id or "",
            rationale="protective stop",
        )
        try:
            result = self.submit(intent, role="protective_stop")
        except VenueError:
            return False
        if not result.accepted or result.order_id is None:
            return False
        with self.journal.transaction() as conn:
            current = self.journal.position(position.venue, position.symbol) or position
            native = replace(current, stop_mode="native")
            self.journal.save_position(conn, native, stop_order_id=result.order_id)
        return True

    def _register_guardian(self, position: Position) -> None:
        with self.journal.transaction() as conn:
            current = self.journal.position(position.venue, position.symbol) or position
            guarded = replace(current, stop_mode="guardian")
            self.journal.save_position(conn, guarded, stop_order_id=None)
        self.journal.guardian_event(position, "registered", position.stop_price)

    def _emergency_close(self, position: Position, reason: str) -> None:
        _log.error("emergency close %s: %s", position.symbol, reason)
        result = self.close_position(
            position.venue, position.symbol, origin="guardian", reason=f"emergency: {reason}"
        )
        if result is None or not result.accepted:
            self.journal.guardian_event(position, "failed", position.stop_price)
            # PRD 8.3 butir 6: stop gagal dan penutupan darurat juga gagal.
            if self.killswitch.state().global_mode is None:
                self.killswitch.activate(mode="kill", trigger="stop_failure", actor=SYSTEM_ACTOR)

    # --- akses baca ------------------------------------------------------------------------

    def snapshot(self) -> RiskSnapshot:
        with self._lock:
            return self.builder.build(cooldown_until=self._cooldown_until)

    def record_pnl(self) -> bool:
        """Catat snapshot ekuitas; dilewati jika ada posisi yang tidak bisa dinilai (review #51)."""
        with self._lock:
            valuation = self.builder.valuation()
            if not valuation.complete:
                _log.warning("pnl snapshot skipped: an open position has no fresh quote")
                return False
            self.journal.record_pnl(self.profile, valuation.equity, valuation.realized)
            try:  # snapshot sudah tercatat; kegagalan di sini tidak boleh membuatnya "gagal"
                enforce_loss_limits(
                    self.journal, self.killswitch, self._engine.limits.config, self._clock(),
                    valuation.equity, actor=SYSTEM_ACTOR,
                )  # fmt: skip
            except Exception:
                _log.exception("loss-limit check failed")
            return True

    def _ensure_day_snapshot(self) -> None:
        """R15/R16 tidak bergantung pada thread PnlRecorder: snapshot yang hilang atau basi
        dicatat di sini sebelum evaluasi (review #51)."""
        # Seluruhnya di dalam try: kegagalan di sini tidak boleh membuat submit (juga exit) raise.
        try:
            latest = self.journal.latest_pnl_at()
            now = self._clock()
            if latest is not None and now - latest <= PNL_STALE_AFTER and _same_day(latest, now):
                return
            self.record_pnl()
        except Exception:
            _log.exception("recording pnl snapshot before evaluation failed")


# --- fungsi bantu --------------------------------------------------------------------------


def _base_fee(fill: Fill, base: str) -> Decimal:
    return fill.fee if fill.fee_asset == base else _ZERO


def _same_day(first: datetime, second: datetime) -> bool:
    return (first + WIB).date() == (second + WIB).date()


def _default_role(intent: OrderIntent) -> OrderRole:
    if not intent.reduce_only:
        return "entry"
    return "protective_stop" if intent.type == "stop_market" else "close"


def _reference_price(intent: OrderIntent, snapshot: RiskSnapshot, engine: RiskEngine) -> Decimal:
    """Harga fill terburuk (sama dengan yang dinilai Risk Engine) untuk exposure in-flight."""
    context = CheckContext(
        intent=intent, snap=snapshot, limits=engine.limits, kind=classify(intent)
    )
    price = context.entry_high or intent.limit_price or intent.trigger_price
    if price is None:
        position = snapshot.position(intent.venue, intent.symbol)
        price = position.avg_entry if position else _ZERO
    return price


def _with_entry_stop(position: Position, record: OrderRecord) -> Position:
    """Stop posisi dari intent entry; saat menambah posisi, ambil stop yang lebih ketat."""
    stop = record.attached_stop_loss
    if stop is None:
        return position
    current = position.stop_price
    tighter = stop if current is None else max(current, stop)
    return replace(position, stop_price=tighter)


def _rejected(intent: OrderIntent, detail: str) -> RiskDecision:
    check = CheckResult("ENGINE", False, "transient", detail=detail)
    return RiskDecision(
        approved=False,
        intent_kind=classify(intent),
        failed_check="ENGINE",
        failure_category="transient",
        checks=(check,),
        config_hash="",
    )
