"""Penjalan strategi: candle tertutup -> sinyal -> (review LLM) -> intent -> Risk Engine -> OMS.

Kode memutuskan di mode `script`; di `llm_filter` LLM hanya boleh menyetujui, menolak,
memperkecil (faktor 0-1), atau mengetatkan stop; di `llm_full` agent memutuskan sendiri lewat
`propose_order` dan tetap dibatasi Risk Engine (FR-SKL-05). Setiap sinyal yang bisa ditindaklanjuti
dicatat dengan idempotency key per candle SEBELUM diproses, sehingga candle yang sama tidak pernah
menghasilkan dua order meski proses restart.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal, Protocol

from taos.domain.rounding import floor_to_step, round_price
from taos.domain.types import Candle, OrderIntent, PriceQuote
from taos.marketdata.source import TIMEFRAMES
from taos.obs import activity
from taos.oms.journal import SignalRecord
from taos.oms.oms import Oms
from taos.skills.events import EventProvider, EventRequest, event_outcome
from taos.skills.library import (
    Direction,
    Side,
    SignalOutcome,
    bullish_holds,
    combine,
    evaluate_signal,
    exit_holds,
    inactive_event,
    position_size,
    stop_price,
)
from taos.skills.loader import Strategy
from taos.skills.regime import uses_funding
from taos.skills.schedule import Cron
from taos.skills.schema import EventSignal

_log = logging.getLogger("taos.skills")
# Ruang untuk fee dan slippage agar ukuran yang dipotong ke R8 tidak ditolak karena pembulatan.
ORDER_CAP_MARGIN = Decimal("0.95")
_HUNDRED = Decimal(100)
FETCH_FACTOR = 3
CATCH_UP = timedelta(hours=1)
CLOSE_MARGIN = timedelta(seconds=30)
_MINUTE = timedelta(minutes=1)  # EMA berawal dari SMA: candle ekstra agar nilainya konvergen

StepStatus = Literal[
    "no_data",
    "no_signal",
    "ignored",
    "duplicate",
    "submitted",
    "rejected",
    "reviewed_out",
    "delegated",
    "error",
]


class StrategyMarket(Protocol):
    def quote(self, symbol: str) -> PriceQuote | None: ...

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]: ...


@dataclass(frozen=True)
class Candidate:
    """Usulan masuk yang dihitung kode; bahan review LLM di mode `llm_filter`."""

    strategy: str
    symbol: str
    signal_id: str
    entry: Decimal
    stop: Decimal
    qty: Decimal
    rationale: str
    strategy_id: str = ""  # untuk alokasi biaya review ke strategi (FR-EVAL-03)
    side: Side = "long"


@dataclass(frozen=True)
class Review:
    action: Literal["approve", "reject"]
    factor: Decimal = Decimal(1)
    tighter_stop: Decimal | None = None
    reason: str = ""


@dataclass(frozen=True)
class StepResult:
    strategy: str
    symbol: str
    status: StepStatus
    detail: str = ""
    signal_id: str | None = None


@dataclass(frozen=True)
class _Step:
    strategy: Strategy
    strategy_id: str
    symbol: str
    signal_id: str
    outcome: SignalOutcome
    closed: list[Candle]

    def result(self, status: StepStatus, detail: str) -> StepResult:
        return StepResult(self.strategy.spec.name, self.symbol, status, detail, self.signal_id)


class SlotLedger(Protocol):
    """Ledger eksekusi scheduler (FR-SCH-02): satu run per (job, slot), juga lintas restart."""

    def claim(self, job: str, slot: datetime, *, retry_errors: bool = False) -> bool: ...

    def last_slot(self, job: str) -> datetime | None: ...

    def finish(
        self, job: str, slot: datetime, status: Literal["ok", "error"], detail: str
    ) -> None: ...


Reviewer = Callable[[Candidate], Review]
FullDecider = Callable[[Strategy, str, SignalOutcome, str], str]


class StrategyRunner:
    def __init__(  # noqa: PLR0913 - titik perakitan, semua keyword-only
        self,
        *,
        oms: Oms,
        market: StrategyMarket,
        venue: str,
        strategies: tuple[Strategy, ...],
        reviewer: Reviewer | None = None,
        full_decider: FullDecider | None = None,
        ledger: SlotLedger | None = None,
        events: EventProvider | None = None,
    ) -> None:
        self._oms = oms
        self._events = events  # None: sumber `event` nonaktif, strategi tidak masuk (B52)
        self._ledger = ledger
        self._market = market
        self._venue = venue
        self._reviewer = reviewer
        self._full_decider = full_decider
        self._entries: list[tuple[Strategy, str, Cron]] = []
        self._due: dict[str, datetime] = {}  # strategi -> slot (menit cron) yang belum selesai
        self._last_attempt: dict[str, datetime] = {}
        self._last_tick: datetime | None = None
        for strategy in strategies:
            self._entries.append(self._register(strategy))

    def update_status(self, name: str, status: str) -> None:
        """Kurator mengubah status (B28): berlaku di tick berikutnya tanpa restart. `archived`
        berhenti dijalankan; `watch` hanya keluar. Penggantian list atomik (dibaca loop utama)."""
        updated: list[tuple[Strategy, str, Cron]] = []
        for strategy, strategy_id, cron in self._entries:
            current = strategy
            if strategy.spec.name == name:
                if status not in {"active", "watch"}:
                    continue
                current = replace(
                    strategy, spec=strategy.spec.model_copy(update={"status": status})
                )
            updated.append((current, strategy_id, cron))
        self._entries = updated

    @property
    def strategy_ids(self) -> dict[str, str]:
        return {s.spec.name: sid for s, sid, _ in self._entries}

    def _register(self, strategy: Strategy) -> tuple[Strategy, str, Cron]:
        spec = strategy.spec
        if spec.venues and self._venue not in spec.venues:
            raise ValueError(f"strategy {spec.name} does not run on venue {self._venue}")
        if spec.decision_mode == "llm_filter" and self._reviewer is None:
            raise ValueError(f"strategy {spec.name} needs an LLM reviewer (llm_filter)")
        if spec.decision_mode == "llm_full" and self._full_decider is None:
            raise ValueError(f"strategy {spec.name} needs an agent (llm_full)")
        if uses_funding(spec.signals) and not self._perp():
            # Funding tidak ada di spot: filter yang tak mungkin bekerja ditolak, bukan diabaikan
            # diam-diam (strategi akan jalan tanpa filter yang diyakini operator).
            raise ValueError(
                f"strategy {spec.name} uses regime funding_max_pct_hour, which needs a perp venue"
            )
        cron = Cron.parse(spec.schedule)
        with self._oms.lock:  # koneksi journal dibagi dengan thread guardian
            strategy_id = self._oms.journal.ensure_strategy(
                spec.name, spec.version, created_by=spec.created_by
            )
        # Override yang melonggarkan menghentikan startup (fail-closed), bukan diam-diam diabaikan.
        self._oms.register_strategy(strategy_id, spec.risk_overrides)
        return strategy, strategy_id, cron

    def tick(self, now: datetime) -> list[StepResult]:
        """Jalankan strategi yang jadwalnya jatuh sejak tick terakhir, maksimal sekali per menit.

        Jadwal yang terlewat (tick lambat karena sesi LLM, proses sibuk) dikejar sampai
        `CATCH_UP`; run yang berakhir error dicoba lagi menit berikutnya (review silang #48).
        Dengan ledger (daemon), slot yang sudah selesai tidak pernah dijalankan ulang setelah
        restart, dan slot yang terlewat saat daemon mati dikejar sekali (FR-SCH-05, #71).
        """
        minute = now.replace(second=0, microsecond=0)
        first = self._last_tick is None
        window = self._window(minute)
        self._last_tick = minute
        results: list[StepResult] = []
        for strategy, strategy_id, cron in self._entries:
            name = strategy.spec.name
            slot = self._latest_match(strategy, cron, window, minute, startup=first)
            if slot is not None:
                self._due[name] = slot
            due = self._due.get(name)
            if due is None or self._last_attempt.get(name) == minute:
                continue
            if not self._claim(name, due):
                self._due.pop(name, None)
                continue
            self._last_attempt[name] = minute
            run = self.run_strategy(strategy, strategy_id, now=now)
            failed = any(r.status == "error" for r in run)
            self._finish(name, due, run, failed=failed)
            if not failed:
                self._due.pop(name, None)
            results.extend(run)
        return results

    def _latest_match(
        self,
        strategy: Strategy,
        cron: Cron,
        window: list[datetime],
        minute: datetime,
        *,
        startup: bool,
    ) -> datetime | None:
        matches = [m for m in window if cron.matches(m)]
        if not matches and startup and self._ledger is not None:
            matches = self._missed_while_stopped(strategy, cron, minute)
        return matches[-1] if matches else None

    def _missed_while_stopped(
        self, strategy: Strategy, cron: Cron, minute: datetime
    ) -> list[datetime]:
        """Slot cron terakhir sebelum start, bila masih dalam jendela catch-up FR-SCH-05.

        Hanya bila ledger sudah punya riwayat strategi ini (daemon pernah menjalankannya):
        strategi baru atau deploy pertama tidak dianggap "terlewat" (review #84, H3).
        """
        from taos.scheduler.schedule import MAX_CATCH_UP, Schedule, catch_up_window  # noqa: PLC0415

        last = self._ledger_call(lambda lg: lg.last_slot(f"strategy:{strategy.spec.name}"), None)
        if last is None:
            return []
        for back in range(1, int(MAX_CATCH_UP / _MINUTE) + 1):
            candidate = minute - _MINUTE * back
            if candidate <= last:
                return []
            if cron.matches(candidate):
                schedule = Schedule.parse(strategy.spec.schedule, timezone="UTC")
                within = minute - candidate <= catch_up_window(schedule, candidate)
                # Slot ini harus tepat sesudah run terakhir: strategi yang lama nonaktif lalu
                # diaktifkan lagi tidak langsung trading karena slot "terlewat" (review #84).
                adjacent = schedule.next_after(last) == candidate
                return [candidate] if within and adjacent else []
        return []

    def _ledger_call[T](self, call: Callable[[SlotLedger], T], fallback: T) -> T:
        """Ledger hanya pembukuan: error-nya tidak boleh menghentikan loop trading (H1).

        Fail-open: tanpa ledger, strategi tetap jalan; order tetap di-dedupe per candle oleh
        idempotency key sinyal, dan exit tidak boleh terlewat karena state.db sibuk.
        """
        if self._ledger is None:
            return fallback
        try:
            return call(self._ledger)
        except Exception:
            _log.exception("scheduler ledger unavailable; strategy runs without it")
            return fallback

    def _claim(self, name: str, slot: datetime) -> bool:
        return self._ledger_call(
            lambda lg: lg.claim(f"strategy:{name}", slot, retry_errors=True), True
        )

    def _finish(self, name: str, slot: datetime, run: list[StepResult], *, failed: bool) -> None:
        detail = ", ".join(f"{r.symbol}:{r.status}" for r in run)
        status: Literal["ok", "error"] = "error" if failed else "ok"
        self._ledger_call(lambda lg: lg.finish(f"strategy:{name}", slot, status, detail), None)

    def _window(self, minute: datetime) -> list[datetime]:
        if self._last_tick is None or minute <= self._last_tick:
            return [minute]
        first = max(self._last_tick + _MINUTE, minute - CATCH_UP)
        count = int((minute - first) / _MINUTE) + 1
        return [first + _MINUTE * i for i in range(count)]

    def run_strategy(
        self, strategy: Strategy, strategy_id: str, *, now: datetime | None = None
    ) -> list[StepResult]:
        results: list[StepResult] = []
        for symbol in strategy.spec.symbols:
            span = activity.start("strategy", strategy.spec.name, symbol=symbol,
                                  timeframe=strategy.spec.timeframe)  # fmt: skip
            error: str | None = None
            try:
                result = self._run_symbol(strategy, strategy_id, symbol, now)
            except Exception as exc:
                # Satu simbol yang error tidak menghentikan simbol/strategi lain.
                _log.exception("strategy %s on %s failed", strategy.spec.name, symbol)
                error = type(exc).__name__
                result = StepResult(strategy.spec.name, symbol, "error", error)
            # Status = kode langkah (no_signal, entered, ...); `detail` teks bebas TIDAK pernah
            # dikirim (review L): error hanya nama tipe exception.
            activity.end(span, result.status, error=error)
            results.append(result)
        return results

    def _run_symbol(
        self, strategy: Strategy, strategy_id: str, symbol: str, now: datetime | None
    ) -> StepResult:
        spec = strategy.spec
        fetched = self._market.candles(symbol, spec.timeframe, spec.lookback * FETCH_FACTOR)
        closed = _closed(fetched, spec.timeframe, now)
        if len(closed) < spec.lookback:
            return StepResult(spec.name, symbol, "no_data", f"{len(closed)} closed candles")
        funding = self._funding(symbol) if uses_funding(spec.signals) else None
        scripted = [
            evaluate_signal(s, closed, funding)
            for s in spec.signals
            if not isinstance(s, EventSignal)
        ]
        outcome = self._with_exit_state(strategy, symbol, combine(scripted), closed)
        events = tuple(s for s in spec.signals if isinstance(s, EventSignal))
        if events:
            request = EventRequest(
                spec.name, strategy_id, symbol, events[0], now or datetime.now(UTC)
            )
            outcome = self._confirm(strategy, outcome, events, request)
        action = self._action(strategy, strategy_id, symbol, outcome)
        if isinstance(action, tuple):
            return StepResult(spec.name, symbol, *action)
        # Arah yang dicatat = aksi: long/short = buka, flat = tutup (apa pun sisinya).
        step = _Step(strategy, strategy_id, symbol, "", replace(outcome, direction=action), closed)
        with self._oms.lock:
            signal_id = self._oms.journal.record_signal(self._signal_record(step))
        if signal_id is None:
            return StepResult(spec.name, symbol, "duplicate", self._key(step))
        step = replace(step, signal_id=signal_id)
        if action == "flat":
            return self._exit(step)
        if spec.decision_mode == "llm_full" and self._full_decider is not None:
            detail = self._full_decider(strategy, symbol, outcome, signal_id)
            return step.result("delegated", detail)
        return self._enter(step)

    def _funding(self, symbol: str) -> Decimal | None:
        """Rate funding per jam dari sumber data; gagal atau tak ada = None (regime menutup)."""
        source = getattr(self._market, "funding_rate", None)
        if source is None:
            return None
        try:
            rate = source(symbol)
        except Exception as exc:
            _log.warning("funding for %s unavailable: %s", symbol, type(exc).__name__)
            return None
        return rate if isinstance(rate, Decimal) else None

    def _confirm(
        self,
        strategy: Strategy,
        outcome: SignalOutcome,
        events: tuple[EventSignal, ...],
        request: EventRequest,
    ) -> SignalOutcome:
        """Event hanya MENGONFIRMASI masuk yang sudah diusulkan script (B52, diperbarui).

        Model hanya ditanya bila posisi baru benar-benar bisa dibuka (biaya LLM): tanpa sinyal
        script, saat memegang posisi, atau saat sisi itu diblokir, event tidak dipanggil dan
        tidak ada sisi yang boleh dibuka. Keluar tidak pernah bergantung pada event.
        """
        if not self._entry_possible(strategy, request.symbol, outcome):
            return replace(outcome, allowed=frozenset())
        confirmations = [self._event(replace(request, spec=e)) for e in events]
        return combine([outcome, *confirmations])

    def _entry_possible(self, strategy: Strategy, symbol: str, outcome: SignalOutcome) -> bool:
        if outcome.direction not in {"long", "flat"} or self._held_side(symbol) is not None:
            return False
        opening: Direction = "long" if outcome.direction == "long" else "short"
        return self._open_blocked(strategy, opening, outcome) is None

    def _event(self, request: EventRequest) -> SignalOutcome:
        """Penyedia event bisa gagal; kegagalan apa pun = tidak ada konfirmasi (fail-closed)."""
        if self._events is None:
            return inactive_event(request.spec, "no LLM/research wiring for events")
        try:
            view = self._events.current(request)
        except Exception as exc:
            _log.warning("event source for %s failed: %s", request.strategy, type(exc).__name__)
            view = f"event source failed: {type(exc).__name__}"
        return event_outcome(request.spec, view, request.now)

    def _with_exit_state(
        self, strategy: Strategy, symbol: str, outcome: SignalOutcome, closed: list[Candle]
    ) -> SignalOutcome:
        """Saat memegang posisi, kondisi keluar yang masih berlaku menjadi sinyal keluar:
        `flat` untuk long, `long` (bullish) untuk short (F6)."""
        held = self._held_side(symbol)
        if held is None:
            return outcome
        against: Direction = "flat" if held == "long" else "long"
        if outcome.direction == against:
            return outcome
        check = exit_holds if held == "long" else bullish_holds
        for spec in strategy.spec.signals:
            reason = check(spec, closed)
            if reason is not None:
                return SignalOutcome(against, reason)
        return outcome

    def _held_side(self, symbol: str) -> Side | None:
        with self._oms.lock:
            position = self._oms.journal.position(self._venue, symbol)
        if position is None or position.qty == 0:
            return None
        return "long" if position.qty > 0 else "short"

    def _action(
        self, strategy: Strategy, strategy_id: str, symbol: str, outcome: SignalOutcome
    ) -> Direction | tuple[StepStatus, str]:
        """Terjemahkan sinyal menjadi aksi: buka long/short, tutup (`flat`), atau dilewati."""
        if outcome.direction is None:
            return "no_signal", outcome.rationale
        with self._oms.lock:
            position = self._oms.journal.position(self._venue, symbol)
        if position is not None and position.qty != 0:
            if (outcome.direction == "flat") != (position.qty > 0):
                return "ignored", f"{outcome.direction}; holding {position.side}"
            # Strategi hanya menutup posisi miliknya sendiri, bukan milik operator/agent lain.
            owned = position.strategy_id == strategy_id
            return "flat" if owned else ("ignored", "position belongs to another owner")
        opening: Direction = "long" if outcome.direction == "long" else "short"
        blocked = self._open_blocked(strategy, opening, outcome)
        return opening if blocked is None else ("ignored", blocked)

    def _open_blocked(
        self, strategy: Strategy, opening: Direction, outcome: SignalOutcome
    ) -> str | None:
        """Alasan posisi baru tidak boleh dibuka (sisi strategi, filter, atau status watch)."""
        allowed = self._allowed_sides(strategy)
        if opening not in allowed:
            return f"{outcome.direction}; holding=False; sides={sorted(allowed)}"
        if opening not in outcome.allowed:
            # Filter regime/event (B52) hanya membatasi posisi baru; keluar tidak pernah diblokir.
            permitted = ", ".join(sorted(outcome.allowed)) or "none"
            return f"filtered (open {permitted}): {outcome.rationale}"
        if strategy.spec.status == "watch":
            # Kurator menaruhnya di watch (B28): posisi lama boleh ditutup, posisi baru tidak.
            return "watch: exits only"
        return None

    def _perp(self) -> bool:
        with self._oms.lock:
            return self._oms.venue.capabilities().perp

    def _allowed_sides(self, strategy: Strategy) -> frozenset[str]:
        sides = strategy.spec.sides
        wanted = {"long", "short"} if sides == "both" else {sides}
        if not self._perp():
            wanted.discard("short")  # spot tidak bisa short (B36: hanya perps)
        return frozenset(wanted)

    def _key(self, step: "_Step") -> str:
        candle = step.closed[-1].open_time.isoformat()
        spec = step.strategy.spec
        # Nama, bukan id (nama+versi): menaikkan versi tidak boleh men-trade ulang candle yang sama.
        return f"{spec.name}:{self._venue}:{step.symbol}:{spec.timeframe}:{candle}"

    def _signal_record(self, step: "_Step") -> SignalRecord:
        assert step.outcome.direction is not None  # noqa: S101 - dicek _skip_reason
        return SignalRecord(
            step.strategy_id,
            step.symbol,
            self._venue,
            step.outcome.direction,
            self._key(step),
            rationale=f"{step.strategy.spec.name}: {step.outcome.rationale}",
        )

    def _exit(self, step: "_Step") -> StepResult:
        result = self._oms.close_position(
            self._venue,
            step.symbol,
            origin="agent",
            reason=f"{step.strategy.spec.name}: {step.outcome.rationale}",
            signal_id=step.signal_id,
        )
        if result is None:
            return step.result("rejected", "close not possible now")
        return step.result("submitted" if result.accepted else "rejected", result.reason)

    def _enter(self, step: "_Step") -> StepResult:
        candidate = self._candidate(step)
        if isinstance(candidate, str):
            return step.result("rejected", candidate)
        if step.strategy.spec.decision_mode == "llm_filter" and self._reviewer is not None:
            reviewed = _apply_review(candidate, self._review(candidate), self._lot(step.symbol))
            if isinstance(reviewed, str):
                return step.result("reviewed_out", reviewed)
            candidate = reviewed
        perp = self._perp()
        intent = OrderIntent(
            venue=self._venue,
            symbol=step.symbol,
            side="buy" if candidate.side == "long" else "sell",
            leverage=step.strategy.spec.leverage if perp else None,
            type="market",
            qty=candidate.qty,
            attached_stop_loss=candidate.stop,
            origin="agent",
            strategy_id=step.strategy_id,
            signal_id=step.signal_id,
            rationale=candidate.rationale,
        )
        result = self._oms.submit(intent)
        return step.result("submitted" if result.accepted else "rejected", result.reason)

    def _candidate(self, step: "_Step") -> Candidate | str:
        spec = step.strategy.spec
        quote = self._market.quote(step.symbol)
        if quote is None:
            return "no price"
        with self._oms.lock:
            rules = self._oms.venue.market_rules(step.symbol)
        side: Side = "short" if step.outcome.direction == "short" else "long"
        entry = quote.ask if side == "long" else quote.bid
        try:
            raw_stop = stop_price(spec.stop, entry, step.closed, side)
            # Stop jual (long) dibulatkan naik, stop beli (short) turun: terpicu lebih awal.
            stop = round_price(raw_stop, rules.tick_size, side="sell" if side == "long" else "buy")
            equity = self._oms.snapshot().equity
            sized = position_size(
                spec.sizing, equity=equity, entry=entry, stop=stop, side=side, candles=step.closed
            )
        except ValueError as exc:
            return str(exc)
        limits = self._oms.limits_for(step.strategy_id).config
        cap = equity * limits.max_order_pct / _HUNDRED / entry * ORDER_CAP_MARGIN
        qty = floor_to_step(min(sized, cap), rules.lot_size)
        if qty <= 0:
            return "size rounds to zero"
        rationale = f"{spec.name}: {side} {step.outcome.rationale}; stop {stop}; size {qty}"
        return Candidate(spec.name, step.symbol, step.signal_id, entry, stop, qty, rationale,
                         step.strategy_id, side)  # fmt: skip

    def _lot(self, symbol: str) -> Decimal:
        with self._oms.lock:
            return self._oms.venue.market_rules(symbol).lot_size

    def _review(self, candidate: Candidate) -> Review:
        assert self._reviewer is not None  # noqa: S101 - dijamin _register
        try:
            return self._reviewer(candidate)
        except Exception as exc:
            # Reviewer gagal = tidak ada persetujuan (fail-closed).
            _log.warning("review of %s failed: %s", candidate.signal_id, exc)
            return Review("reject", reason=f"review failed: {type(exc).__name__}")


def _closed(candles: list[Candle], timeframe: str, now: datetime | None) -> list[Candle]:
    """Candle tertutup; dengan `now`, juga harus sudah lewat waktu tutup + margin.

    Jam lokal yang lebih cepat dari bursa bisa membuat candle yang belum selesai ditandai tertutup.
    """
    if now is None:
        return [c for c in candles if c.closed]
    span = TIMEFRAMES[timeframe]
    return [c for c in candles if c.closed and c.open_time + span + CLOSE_MARGIN <= now]


def _apply_review(candidate: Candidate, review: Review, lot: Decimal) -> Candidate | str:
    """LLM hanya boleh memperkecil ukuran dan mengetatkan stop (FR-SKL-05)."""
    if review.action == "reject":
        return f"reviewer rejected: {review.reason}"
    if not Decimal(0) < review.factor <= 1:
        return "reviewer factor must be in (0, 1]"
    qty = floor_to_step(candidate.qty * review.factor, lot)
    if qty <= 0:
        return "reviewed size rounds to zero"
    stop = candidate.stop
    tighter = review.tighter_stop
    if tighter is not None and _tightens(candidate, tighter):
        stop = tighter
    reason = (
        f"{candidate.rationale}; review: {review.reason}" if review.reason else candidate.rationale
    )
    return replace(candidate, qty=qty, stop=stop, rationale=reason)


def _tightens(candidate: Candidate, stop: Decimal) -> bool:
    """Stop baru harus di antara stop lama dan entry (lebih dekat), sesuai sisi posisi."""
    if candidate.side == "long":
        return candidate.stop < stop < candidate.entry
    return candidate.entry < stop < candidate.stop
