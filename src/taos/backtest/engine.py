"""Backtest (F2-9): candle historis diputar lewat StrategyRunner, Risk Engine, OMS, dan paper venue
yang sama dengan `taos run`, di atas jam simulasi dan journal di memori.

Urutan setiap candle `t` (semua sinyal dari candle yang SUDAH tutup, FR-SKL-06):

1. open: harga = open candle; stop yang dilompati gap terisi di open (dikurangi slippage).
2. keputusan: strategi hanya melihat candle yang tutup sebelum `t`; order terisi di open `t`.
3. intrabar: jika low menyentuh stop, stop terisi di harga stop dikurangi slippage. Satu-satunya
   kejadian intrabar adalah stop, jadi stop selalu dihitung lebih dulu dari peluang untung.
4. close: harga = close; ekuitas dicatat (juga sumber R15/R16).

Hanya bagian `script` yang dijalankan: strategi mode LLM diuji sebagai strategi script-nya.
Filter `regime` (B52) deterministik dan ikut diputar; sinyal `event` (model aux) dilewati dengan
catatan, karena bagian LLM tidak dinilai lewat backtest (FR-SKL-06).
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from taos.backtest.market import ATR_TIMEFRAME, SimClock, SimMarket
from taos.backtest.results import (
    WINDOW_END,
    BacktestData,
    BacktestOptions,
    BacktestResult,
    Rejection,
    Trade,
)
from taos.backtest.trades import TradeTracker
from taos.config.loader import config_hash
from taos.config.schema import TaosConfig
from taos.domain.types import Candle
from taos.eval.metrics import EquityPoint, buy_and_hold_pct, compute_metrics
from taos.journal import db
from taos.marketdata.source import timeframe_delta
from taos.oms.guardian import StopGuardian
from taos.oms.journal import OmsJournal
from taos.oms.oms import Oms
from taos.oms.snapshot_builder import SnapshotBuilder
from taos.risk.engine import RiskEngine
from taos.risk.killswitch import KillSwitchStore
from taos.risk.snapshot import RiskLimits
from taos.runtime import RuntimeConfigError, paper_native_stop, paper_venue_name
from taos.skills.loader import Strategy
from taos.skills.regime import uses_funding
from taos.skills.runner import CLOSE_MARGIN, StrategyRunner
from taos.skills.schema import EventSignal, is_filter
from taos.venues.base import VenueCapabilities
from taos.venues.paper import PaperVenue
from taos.venues.paper_perp import PaperPerpVenue

__all__ = [
    "BacktestData",
    "BacktestError",
    "BacktestOptions",
    "BacktestResult",
    "atr_gap_notes",
    "candle_coverage",
    "missing_candle_notes",
    "run_backtest",
    "simulation_config",
]

_BPS = Decimal(10_000)
_CENT = Decimal("0.01")
_INTRABAR = timedelta(seconds=1)  # stop intrabar dicatat sedetik sebelum candle tutup
_QUIET = frozenset({"no_data", "no_signal", "ignored"})


class BacktestError(Exception):
    """Backtest tidak bisa dijalankan (periode kosong, strategi tidak cocok dengan profil)."""


def simulation_config(config: TaosConfig) -> tuple[TaosConfig, list[str]]:
    """Backtest = simulasi di venue paper. Profil live/live_micro dinilai Risk Engine sebagai mode
    paper: tanpa ini R2 ("live mode cannot use a paper venue") menolak SEMUA sinyal dan backtest
    selalu 0 trade (Pi, 13 Nov). Batas risiko lain tetap dari profil; R2 untuk trading tidak
    berubah. Batas khusus live_micro (plafon order mikro) tidak ikut disimulasikan."""
    if config.mode not in {"live", "live_micro"}:
        return config, []
    note = (f"risk evaluated in paper mode (profile mode {config.mode}): a backtest is a"
            " simulation; live_micro order caps are not applied")  # fmt: skip
    return config.model_copy(update={"mode": "paper"}), [note]


def run_backtest(
    strategy: Strategy, config: TaosConfig, data: BacktestData, options: BacktestOptions
) -> BacktestResult:
    if options.start >= options.end:
        raise BacktestError("--from must be before --to")
    script, notes = _script_only(strategy)
    config, mode_note = simulation_config(config)
    notes = [*notes, *mode_note]
    conn = db.open_database(Path(":memory:"), "trades")
    try:
        return _Simulation(script, config, data, options, conn).run(notes)
    except (ValueError, RuntimeConfigError) as exc:  # venue/override tidak cocok dengan profil
        raise BacktestError(str(exc)) from None
    finally:
        conn.close()


def candle_coverage(
    data: BacktestData, symbol: str, timeframe: str, period: tuple[datetime, datetime]
) -> tuple[int, int]:
    """(candle yang ada, candle yang diharapkan) di dalam periode `[awal, akhir)`."""
    start, end = period
    span = timeframe_delta(timeframe)
    present = {
        c.open_time
        for c in data.candles.get((symbol, timeframe), ())
        if start <= c.open_time and c.open_time + span <= end
    }
    return len(present), int((end - start) / span)


def missing_candle_notes(
    data: BacktestData, symbols: Sequence[str], timeframe: str, period: tuple[datetime, datetime]
) -> list[str]:
    """Riwayat yang bolong atau lebih pendek dari periode tidak boleh lolos diam-diam."""
    notes: list[str] = []
    for symbol in symbols:
        present, expected = candle_coverage(data, symbol, timeframe, period)
        if present < expected:
            notes.append(
                f"{symbol}: {present} of {expected} candles in the period have data;"
                " results cover those candles only"
            )
    return notes


def atr_gap_notes(data: BacktestData, symbols: Sequence[str], start: datetime) -> list[str]:
    """Risk Engine butuh ATR 1h (R12/R19). Venue yang menyimpan riwayat pendek (Hyperliquid
    ~5000 candle per interval) membuat semua sinyal sebelum riwayat itu ditolak (#115)."""
    notes: list[str] = []
    for symbol in symbols:
        series = data.candles.get((symbol, ATR_TIMEFRAME), ())
        first = series[0].open_time if series else None
        if first is None or first > start:
            since = first.strftime("%Y-%m-%d %H:%M") if first else "never"
            notes.append(
                f"{symbol}: {ATR_TIMEFRAME} ATR history starts {since}; signals"
                " before ATR is available are rejected by the Risk Engine"
            )
    return notes


def _script_only(strategy: Strategy) -> tuple[Strategy, list[str]]:
    spec = strategy.spec
    notes: list[str] = []
    update: dict[str, object] = {}
    if spec.decision_mode != "script":
        notes.append(
            f"decision_mode {spec.decision_mode}: only the script part is backtested (FR-SKL-06)"
        )
        update["decision_mode"] = "script"
    kept = tuple(s for s in spec.signals if not isinstance(s, EventSignal))
    if len(kept) != len(spec.signals):
        if all(is_filter(s) for s in kept):
            raise BacktestError(
                "no script trigger left once the event signal is removed; event signals are"
                " judged by paper/shadow forward tests, not backtests (FR-SKL-06)"
            )
        notes.append(
            "event signal not backtested (LLM part, FR-SKL-06): results show the strategy"
            " without its event filter/trigger; judge the event part in paper/shadow A/B"
        )
        update["signals"] = kept
    if spec.status == "watch":
        # Watch (kurator, B28) hanya melarang posisi baru di live; backtest menilai idenya.
        # Tanpa ini strategi watch selalu 0 trade dan tampak tidak pernah memberi sinyal.
        notes.append(
            "status watch: simulated as active (live opens no new positions while it is in"
            " watch; only exits run there)"
        )
        update["status"] = "active"
    if not update:
        return strategy, []
    return replace(strategy, spec=spec.model_copy(update=update)), notes


class _Simulation:
    def __init__(
        self,
        strategy: Strategy,
        config: TaosConfig,
        data: BacktestData,
        options: BacktestOptions,
        conn: sqlite3.Connection,
    ) -> None:
        self._strategy = strategy
        self._config = config
        self._data = data
        self._options = options
        self._span = timeframe_delta(strategy.spec.timeframe)
        self._slip = options.slippage_bps / _BPS
        self._clock = SimClock(options.start)
        self._market = SimMarket(
            data.candles, data.rules, self._clock, slippage_bps=options.slippage_bps
        )
        self._name = paper_venue_name(config)
        self._venue = self._build_venue(conn)
        self._venue.seed_balance(config.base_currency, config.equity_allocation)
        self._oms = self._build_oms(conn)
        self._guardian = StopGuardian(
            self._oms,
            self._market,
            stop_attach_timeout_s=config.risk.stop_attach_timeout_s,
            clock=self._clock,
        )
        self._runner = StrategyRunner(
            oms=self._oms, market=self._market, venue=self._name, strategies=(strategy,)
        )
        self._tracker = TradeTracker(self._oms, self._venue, self._clock, strategy.spec.symbols)
        self._rejections: list[Rejection] = []
        self._signals = 0
        self._closed_at_end: set[str] = set()

    def _build_venue(self, conn: sqlite3.Connection) -> PaperVenue:
        venue = self._config.venues[self._name]
        # DEX (F7-1): swap spot tanpa stop native; guardian menjaga stop seperti di `taos run`.
        native = venue.chain is None and paper_native_stop(venue.exchange)
        if venue.market == "perp":
            # Perps (F6): leverage, short, likuidasi. Funding historis tidak disimulasikan (0).
            return PaperPerpVenue(self._name, self._market, conn, native_stop=native,
                                  fee_bps=self._options.fee_bps, clock=self._clock)  # fmt: skip
        return PaperVenue(self._name, self._market, conn,
                          capabilities=VenueCapabilities(native_stop=native),
                          fee_bps=self._options.fee_bps, clock=self._clock)  # fmt: skip

    def _build_oms(self, conn: sqlite3.Connection) -> Oms:
        config = self._config
        journal = OmsJournal(conn, clock=self._clock)
        killswitch = KillSwitchStore(conn, clock=self._clock)
        builder = SnapshotBuilder(
            config=config,
            venue=self._venue,
            venue_kind="paper",
            journal=journal,
            market=self._market,
            killswitch=killswitch,
            fee_rate=self._options.fee_bps / _BPS,
            clock=self._clock,
        )
        engine = RiskEngine(RiskLimits.from_config(config), config_hash=config_hash(config))
        # Venue simulasi baru selalu cocok dengan journal kosong: rekonsiliasi awal sehat (R5).
        journal.record_reconciliation(self._name, "ok", [], [])
        return Oms(
            profile="backtest",
            venue=self._venue,
            engine=engine,
            journal=journal,
            builder=builder,
            killswitch=killswitch,
            clock=self._clock,
        )

    # --- putaran ---------------------------------------------------------------------------

    def run(self, notes: list[str]) -> BacktestResult:
        timeline = self._timeline()
        if not timeline:
            raise BacktestError("no closed candles in the requested period")
        equity = [EquityPoint(self._options.start, self._config.equity_allocation)]
        for open_time, bars in timeline:
            self._open_phase(open_time, bars)
            self._decide()
            self._intrabar(open_time, bars)
            equity.append(self._close_phase(open_time, bars))
        if self._options.close_at_end:
            equity = [*equity[:-1], self._close_all()]
        return self._result(timeline, equity, notes)

    def _close_all(self) -> EquityPoint:
        """Tutup semua posisi di close terakhir lewat OMS: fee dan slippage dibayar seperti exit
        biasa, dan trade-nya ikut dihitung (bukan dinilai di harga mark tanpa biaya keluar)."""
        for symbol in self._strategy.spec.symbols:
            position = self._oms.journal.position(self._name, symbol)
            if position is not None and position.qty != 0:
                self._oms.close_position(
                    self._name, symbol, origin="operator", reason="backtest window end"
                )
                self._closed_at_end.add(symbol)
        self._settle()
        self._oms.record_pnl()
        return EquityPoint(self._clock(), self._oms.builder.valuation().equity)

    def _timeline(self) -> list[tuple[datetime, dict[str, Candle]]]:
        spec = self._strategy.spec
        by_time: dict[datetime, dict[str, Candle]] = {}
        for symbol in spec.symbols:
            for candle in self._data.candles.get((symbol, spec.timeframe), ()):
                inside = self._options.start <= candle.open_time
                if inside and candle.open_time + self._span <= self._options.end:
                    by_time.setdefault(candle.open_time, {})[symbol] = candle
        return sorted(by_time.items())

    def _open_phase(self, open_time: datetime, bars: dict[str, Candle]) -> None:
        self._clock.now = open_time + CLOSE_MARGIN
        for symbol, bar in bars.items():
            self._market.set_price(symbol, bar.open)
        self._settle()

    def _decide(self) -> None:
        strategy = self._strategy
        sid = self._runner.strategy_ids[strategy.spec.name]
        for step in self._runner.run_strategy(strategy, sid, now=self._clock()):
            if step.status in _QUIET:
                continue
            self._signals += 1
            if step.status in {"rejected", "error"}:
                self._rejections.append(Rejection(self._clock(), step.symbol, step.detail))
        self._tracker.observe()

    def _intrabar(self, open_time: datetime, bars: dict[str, Candle]) -> None:
        self._clock.now = open_time + self._span - _INTRABAR
        touched = False
        for symbol, bar in bars.items():
            level = self._stop_level(symbol)
            if level is None:
                continue
            trigger, long = level
            # Bid/ask simulasi = harga x (1 -/+ slippage): sama dengan aturan trigger paper venue.
            # Short (F6): stop beli tersentuh saat ask naik ke trigger, di high candle.
            if long and bar.low * (1 - self._slip) <= trigger:
                self._market.set_price(symbol, min(trigger, bar.open))
                touched = True
            elif not long and bar.high * (1 + self._slip) >= trigger:
                self._market.set_price(symbol, max(trigger, bar.open))
                touched = True
        if touched:
            self._settle()

    def _close_phase(self, open_time: datetime, bars: dict[str, Candle]) -> EquityPoint:
        self._clock.now = open_time + self._span
        for symbol, bar in bars.items():
            self._market.set_price(symbol, bar.close)
        self._settle()
        self._oms.record_pnl()
        return EquityPoint(self._clock(), self._oms.builder.valuation().equity)

    def _settle(self) -> None:
        """Order terbuka diperiksa di harga sekarang: trigger stop, fill, proteksi, guardian."""
        self._venue.process_market()
        self._oms.sync()
        self._guardian.tick()
        self._tracker.observe()

    def _stop_level(self, symbol: str) -> tuple[Decimal, bool] | None:
        """Harga trigger stop dan apakah posisinya long."""
        journal = self._oms.journal
        position = journal.position(self._name, symbol)
        if position is None or position.qty == 0:
            return None
        trigger = position.stop_price
        if position.stop_mode == "native":
            stop_id = journal.stop_order_id(self._name, symbol)
            record = journal.order(stop_id) if stop_id else None
            trigger = record.trigger_price if record else None
        return None if trigger is None else (trigger, position.qty > 0)

    # --- hasil -----------------------------------------------------------------------------

    def _result(
        self,
        timeline: list[tuple[datetime, dict[str, Candle]]],
        equity: list[EquityPoint],
        notes: list[str],
    ) -> BacktestResult:
        spec = self._strategy.spec
        trades = tuple(self._label(t) for t in self._tracker.trades(self._market.price))
        # Trade yang masih terbuka tampil di daftar, tetapi tidak dihitung menang/kalah.
        closed = [t.pnl for t in trades if t.exit_reason != "open"]
        metrics = compute_metrics(equity, closed, fees=self._tracker.fees())
        return BacktestResult(
            strategy=spec.name,
            version=spec.version,
            timeframe=spec.timeframe,
            symbols=spec.symbols,
            options=self._options,
            metrics=metrics,
            buy_and_hold_pct=self._buy_and_hold(timeline),
            trades=trades,
            equity=tuple(equity),
            rejections=tuple(self._rejections),
            signals=self._signals,
            notes=tuple(notes + self._coverage() + self._warnings()),
        )

    def _label(self, trade: Trade) -> Trade:
        forced_now = trade.exit_reason == "forced" and trade.exit_at == self._clock()
        if forced_now and trade.symbol in self._closed_at_end:
            return replace(trade, exit_reason=WINDOW_END)
        return trade

    def _buy_and_hold(self, timeline: list[tuple[datetime, dict[str, Candle]]]) -> Decimal | None:
        """Baseline FR-EVAL-01: beli di open pertama, jual di close terakhir, bobot sama."""
        prices: list[tuple[Decimal, Decimal]] = []
        for symbol in self._strategy.spec.symbols:
            bars = [bars[symbol] for _, bars in timeline if symbol in bars]
            if bars:
                prices.append((bars[0].open, bars[-1].close))
        return buy_and_hold_pct(prices, fee_rate=self._options.fee_bps / _BPS, slippage=self._slip)

    def _coverage(self) -> list[str]:
        """Riwayat yang bolong atau lebih pendek dari periode tidak boleh lolos diam-diam."""
        spec, options = self._strategy.spec, self._options
        return missing_candle_notes(
            self._data, spec.symbols, spec.timeframe, (options.start, options.end)
        )

    def _warnings(self) -> list[str]:
        warnings: list[str] = []
        allowed = self._config.risk.allowlist.get(self._name, ())
        for symbol in self._strategy.spec.symbols:
            if symbol not in allowed:
                warnings.append(f"{symbol} is not in the {self._name} allowlist: R3 rejects it")
        warnings.extend(atr_gap_notes(self._data, self._strategy.spec.symbols, self._options.start))
        for symbol in self._strategy.spec.symbols:
            dust = self._oms.journal.dust_qty(self._name, symbol)
            price = self._market.price(symbol)
            if dust > 0 and price is not None:
                # Sisa di bawah lot/min_notional tidak bisa dijual (FR-OMS-04) tetapi tetap
                # dihitung di ekuitas; tanpa catatan ini jumlah PnL trade tampak tidak cocok.
                warnings.append(
                    f"{symbol}: {dust} leftover dust worth {(dust * price).quantize(_CENT)}"
                    " is included in equity but not in trade PnL"
                )
        if isinstance(self._venue, PaperPerpVenue):
            warnings.append("perps: historical funding is not simulated (charged 0)")
        if uses_funding(self._strategy.spec.signals):
            warnings.append(
                "regime funding_max_pct_hour: historical funding is unavailable in backtests, so"
                " no side may open (fail-closed); judge this filter in paper/live forward tests"
            )
        chain = self._config.venues[self._name].chain
        if chain is not None:
            # Quote DEX historis tidak tersedia: Jupiter tidak menyimpannya, dan QuoterV2 hanya
            # bisa disimulasikan di blok lama lewat node arsip (berbayar), bukan RPC publik.
            provider = "Jupiter" if chain == "solana" else "Uniswap v3 (QuoterV2)"
            warnings.append(
                f"DEX: historical {provider} price impact and gas are unavailable;"
                " fills use reference candles"
                f" with a constant {self._options.fee_bps} bps fee and"
                f" {self._options.slippage_bps} bps slippage, stops guarded (no native stop)"
            )
        kill = self._oms.killswitch.state()
        if kill.active_for(self._name):
            warnings.append("kill switch tripped during the backtest; later entries were refused")
        return warnings
