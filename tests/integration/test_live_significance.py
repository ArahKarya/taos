"""Signifikansi live (Q1 §3, B64): journal -> SigTrade, dua jendela, percobaan, harga cache."""

import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from taos.config.profile import ProfilePaths
from taos.eval import live_significance
from taos.eval.live_prices import DuckCandles, FirstAvailable, PricesUnavailable, RpcCandles
from taos.eval.live_significance import (
    RECENT_TRADES,
    LiveSignificance,
    compute,
    evaluate,
    load_trades,
)
from taos.eval.significance import default_seed
from taos.eval.trials import Trial, record_trial
from taos.journal import db
from tests.integration.sigseed import (
    HOUR,
    NOW,
    SeedTrade,
    _leg,  # pyright: ignore[reportPrivateUsage]
    alternating,
    make_sig_profile,
    seed_candles,
    seed_trades,
    spaced,
    start_for,
)

D = Decimal


@pytest.fixture
def paths() -> ProfilePaths:
    return make_sig_profile()


def _journal(paths: ProfilePaths) -> sqlite3.Connection:
    return sqlite3.connect(f"{paths.trades_db.resolve().as_uri()}?mode=ro", uri=True)


@pytest.fixture
def market(paths: ProfilePaths) -> Iterator[DuckCandles]:
    source = DuckCandles(paths.market_db)
    yield source
    source.close()


def _seed(paths: ProfilePaths, trades: list[SeedTrade], candles: int) -> list[Decimal]:
    closes = alternating(candles)
    start = start_for(candles)
    seed_candles(paths, closes, start=start)
    seed_trades(paths, closes, trades, start=start)
    return closes


def _compute(paths: ProfilePaths, market: DuckCandles, *, trials: int = 1) -> LiveSignificance:
    conn = _journal(paths)
    try:
        found = load_trades(conn, "momentum", fee_bps=D(10))
    finally:
        conn.close()
    return compute(found, market, strategy="momentum", timeframe="1h", trials=trials, now=NOW,
                   since=NOW - timedelta(days=180))  # fmt: skip


# --- trade dari journal --------------------------------------------------------------------


def test_ret_and_cost_come_from_realized_pnl_fees_and_entry_notional(paths: ProfilePaths) -> None:
    _seed(paths, [SeedTrade(0)], 4)
    conn = _journal(paths)
    try:
        found = load_trades(conn, "momentum", fee_bps=D(10))
    finally:
        conn.close()

    (only,) = found.trades
    # Beli 100 (fee 0.1) jual 105 (fee 0.105): pnl 4.795 atas notional 100.
    assert only.trade.ret == D("0.04795")
    assert only.trade.cost == D("0.00205")
    assert only.trade.side == "long"
    assert only.trade.symbol == "BTC/USDT"
    assert only.trade.exit_at - only.trade.entry_at == HOUR
    assert not only.assumed_cost


def test_sell_entry_is_a_short(paths: ProfilePaths) -> None:
    _seed(paths, [SeedTrade(1, side="sell")], 4)
    conn = _journal(paths)
    try:
        (only,) = load_trades(conn, "momentum", fee_bps=D(10)).trades
    finally:
        conn.close()

    assert only.trade.side == "short"
    assert only.trade.ret == (D(105) - D(100) - D("0.205")) / D(105)


def test_base_asset_fee_is_valued_at_the_fill_price(paths: ProfilePaths) -> None:
    _seed(paths, [SeedTrade(0, fee_asset="BTC")], 4)
    conn = _journal(paths)
    try:
        (only,) = load_trades(conn, "momentum", fee_bps=D(10)).trades
    finally:
        conn.close()

    assert only.trade.cost == D("0.00205")  # 0.001 BTC x 100 + 0.001 BTC x 105, per notional 100


def test_unvaluable_fee_uses_the_assumption_and_says_so(
    paths: ProfilePaths, market: DuckCandles
) -> None:
    _seed(paths, [SeedTrade(0, fee_asset="BNB")], 4)
    conn = _journal(paths)
    try:
        found = load_trades(conn, "momentum", fee_bps=D(10))
    finally:
        conn.close()

    (only,) = found.trades
    assert only.assumed_cost
    assert only.trade.cost == D("0.002")  # 2 fill x 10 bps
    result = compute(found, market, strategy="momentum", timeframe="1h", trials=1, now=NOW,
                     since=NOW - timedelta(days=180))  # fmt: skip
    assert result.all is not None
    assert any("assumed fee" in note for note in result.all.notes)


def test_entry_without_fills_uses_the_order_average_price(paths: ProfilePaths) -> None:
    _seed(paths, [SeedTrade(0, fills=False)], 4)
    conn = _journal(paths)
    try:
        (only,) = load_trades(conn, "momentum", fee_bps=D(10)).trades
    finally:
        conn.close()

    assert only.trade.ret == (D(5) - D("0.205")) / D(100)


def test_other_strategies_and_open_trades_are_ignored(paths: ProfilePaths) -> None:
    closes = alternating(12)
    start = start_for(12)
    seed_trades(paths, closes, [SeedTrade(0)], start=start)
    seed_trades(paths, closes, [SeedTrade(4)], start=start, strategy="other")
    conn = db.open_database(paths.trades_db, "trades")
    try:
        with db.transaction(conn):
            conn.execute("UPDATE trades SET closed_at = NULL, realized_pnl = NULL"
                         " WHERE strategy_id = 'st-other'")  # fmt: skip
    finally:
        conn.close()
    conn = _journal(paths)
    try:
        assert len(load_trades(conn, "momentum", fee_bps=D(10)).trades) == 1
        assert load_trades(conn, "other", fee_bps=D(10)).trades == ()
    finally:
        conn.close()


def _extra_fill(paths: ProfilePaths, strategy: str | None, at: datetime, *,
                parent: str | None = None, role: str = "close") -> None:  # fmt: skip
    """Fill lain pada venue+simbol yang sama selama trade `momentum` terbuka (fee 7 USDT)."""
    conn = db.open_database(paths.trades_db, "trades")
    try:
        with db.transaction(conn):
            sid = None
            if strategy is not None:
                sid = f"st-{strategy}"
                conn.execute("INSERT OR IGNORE INTO strategies VALUES (?, ?, '1.0.0', 'active', 0,"
                             " 'operator', ?)", (sid, strategy, NOW.isoformat()))  # fmt: skip
            order = _leg(conn, sid, "buy", role, D(100), (D(7), "USDT"), at)  # type: ignore[arg-type]
            if parent is not None:
                conn.execute("UPDATE orders SET parent_order_id = ? WHERE id = ?", (parent, order))
    finally:
        conn.close()


def _entry_order(paths: ProfilePaths) -> str:
    conn = _journal(paths)
    try:
        return str(conn.execute("SELECT entry_order_id FROM trades").fetchone()[0])
    finally:
        conn.close()


def _only(paths: ProfilePaths) -> Any:
    conn = _journal(paths)
    try:
        (only,) = load_trades(conn, "momentum", fee_bps=D(10)).trades
    finally:
        conn.close()
    return only


def test_overlapping_other_strategy_fill_is_not_charged_to_the_trade(paths: ProfilePaths) -> None:
    """Review M3: fill strategi lain pada simbol yang sama tidak menggelembungkan biaya trade
    (biaya besar = p anti-konservatif). Atribusinya ambigu -> asumsi fee venue + catatan."""
    _seed(paths, [SeedTrade(0, hold=2)], 4)
    _extra_fill(paths, "other", start_for(4) + HOUR + timedelta(minutes=59))

    only = _only(paths)

    assert only.assumed_cost
    assert only.trade.cost == D("0.002")  # 2 fill x 10 bps, bukan 7 USDT fill strategi lain


def test_child_stop_and_operator_close_belong_to_the_trade(paths: ProfilePaths) -> None:
    _seed(paths, [SeedTrade(0, hold=2)], 4)
    inside = start_for(4) + HOUR + timedelta(minutes=59)
    _extra_fill(paths, None, inside, parent=_entry_order(paths), role="protective_stop")
    _extra_fill(paths, None, inside + timedelta(minutes=1))  # operator/guardian: tanpa strategi

    only = _only(paths)

    assert not only.assumed_cost
    assert only.trade.cost == (D("0.1") + D("0.1") + D(14)) / D(100)  # entry 100, exit 100


def test_closed_trade_without_realized_pnl_is_skipped(paths: ProfilePaths) -> None:
    """Review L4: baris rusak (CHECK dilewati) tidak boleh membuat evaluasi melempar."""
    _seed(paths, [SeedTrade(0), SeedTrade(4)], 8)
    conn = db.open_database(paths.trades_db, "trades")
    try:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        with db.transaction(conn):
            conn.execute("UPDATE trades SET realized_pnl = NULL WHERE rowid ="
                         " (SELECT MIN(rowid) FROM trades)")  # fmt: skip
    finally:
        conn.close()
    conn = _journal(paths)
    try:
        found = load_trades(conn, "momentum", fee_bps=D(10))
    finally:
        conn.close()

    assert len(found.trades) == 1


# --- jendela, status, seed -----------------------------------------------------------------


def test_perfect_timing_is_strong_in_both_windows(paths: ProfilePaths, market: DuckCandles) -> None:
    _seed(paths, spaced(25), 102)

    result = _compute(paths, market)

    assert result.all is not None
    assert result.recent is not None
    assert result.all.status == "strong"
    assert result.all.trades == result.recent.trades == 25
    assert result.all.episodes == 25
    assert result.trials == 1
    assert result.complete


def test_recent_window_is_the_last_30_closed_trades(
    paths: ProfilePaths, market: DuckCandles
) -> None:
    _seed(paths, spaced(40), 162)

    result = _compute(paths, market)

    assert result.all is not None
    assert result.recent is not None
    assert result.all.trades == 40
    assert result.recent.trades == RECENT_TRADES == 30
    assert result.recent.seed != result.all.seed


def test_all_window_starts_at_since(paths: ProfilePaths, market: DuckCandles) -> None:
    _seed(paths, spaced(25), 102)
    conn = _journal(paths)
    try:
        found = load_trades(conn, "momentum", fee_bps=D(10))
    finally:
        conn.close()

    # Trade ke-i keluar pada jam 4i + 1 lewat 59 menit: sejak jam 61 tinggal trade 15..24.
    since = start_for(102) + HOUR * 61
    result = compute(found, market, strategy="momentum", timeframe="1h", trials=1, now=NOW,
                     since=since)  # fmt: skip

    assert result.all is not None
    assert result.recent is not None
    assert result.all.trades == 10
    assert result.recent.trades == 25


def test_side_is_kept_in_a_falling_market(paths: ProfilePaths, market: DuckCandles) -> None:
    """Short acak di pasar turun juga untung: tanpa timing, hasilnya mirip acak."""
    closes = [D(300) - D(2) * i for i in range(102)]
    start = start_for(102)
    seed_candles(paths, closes, start=start)
    seed_trades(paths, closes, spaced(25, side="sell"), start=start)

    result = _compute(paths, market)

    assert result.all is not None
    assert result.all.status == "random_like"
    assert result.all.observed_pct > 0


def test_trials_adjust_p(paths: ProfilePaths, market: DuckCandles) -> None:
    _seed(paths, spaced(25), 102)

    result = _compute(paths, market, trials=7)

    assert result.all is not None
    assert result.all.trials == 7
    assert result.all.p_adjusted is not None
    assert result.all.p_value is not None
    assert result.all.p_adjusted > result.all.p_value


def test_seed_and_output_are_deterministic(paths: ProfilePaths, market: DuckCandles) -> None:
    _seed(paths, spaced(25), 102)

    first, second = _compute(paths, market), _compute(paths, market)

    assert first.to_dict() == second.to_dict()
    entry = start_for(102) + timedelta(minutes=59)
    expected = default_seed("momentum", "live", entry.isoformat(), NOW.date().isoformat(), 25)
    assert first.all is not None
    assert first.all.seed == expected


def test_no_closed_trades_gives_nulls(paths: ProfilePaths, market: DuckCandles) -> None:
    db.open_database(paths.trades_db, "trades").close()

    result = _compute(paths, market)

    assert result.all is None
    assert result.recent is None
    assert result.to_dict() == {
        "all": None, "recent": None, "trials": 1, "computed_at": "2026-11-11T05:00:00Z",
    }  # fmt: skip


def test_missing_candles_exclude_trades_without_fetching(
    paths: ProfilePaths, market: DuckCandles
) -> None:
    seed_trades(paths, alternating(102), spaced(25), start=start_for(102))
    seed_candles(paths, alternating(2), start=start_for(102) - HOUR * 500)

    result = _compute(paths, market)

    assert result.all is not None
    assert result.all.trades == 0
    assert result.all.excluded == 25
    assert result.all.status == "insufficient"


def test_unavailable_prices_are_noted_and_marked_incomplete(paths: ProfilePaths) -> None:
    _seed(paths, spaced(25), 102)

    def broken(
        _symbol: str, _timeframe: str, _start: datetime, _end: datetime
    ) -> list[tuple[datetime, Decimal]]:
        raise PricesUnavailable("market cache is locked by the running daemon")

    conn = _journal(paths)
    try:
        found = load_trades(conn, "momentum", fee_bps=D(10))
    finally:
        conn.close()
    result = compute(found, broken, strategy="momentum", timeframe="1h", trials=1, now=NOW,
                     since=NOW - timedelta(days=180))  # fmt: skip

    assert not result.complete
    assert result.all is not None
    assert result.all.excluded == 25
    assert any("locked by the running daemon" in note for note in result.all.notes)


# --- sumber harga ----------------------------------------------------------------------------


def test_duck_source_returns_only_closed_candles_in_range(paths: ProfilePaths) -> None:
    seed_candles(paths, alternating(5), start=NOW - HOUR * 4)  # candle terakhir masih berjalan
    source = DuckCandles(paths.market_db)
    try:
        rows = source("BTC/USDT", "1h", NOW - HOUR * 3, NOW)
    finally:
        source.close()

    assert [at for at, _close in rows] == [NOW - HOUR * 3, NOW - HOUR * 2, NOW - HOUR]


def test_duck_source_prefers_the_venue_with_most_candles(paths: ProfilePaths) -> None:
    seed_candles(paths, alternating(6), start=NOW - HOUR * 6)
    seed_candles(paths, [D(1)] * 2, start=NOW - HOUR * 6, venue="okx")
    source = DuckCandles(paths.market_db)
    try:
        rows = source("BTC/USDT", "1h", NOW - HOUR * 6, NOW)
    finally:
        source.close()

    assert [c for _at, c in rows] == alternating(6)


def test_duck_source_without_cache_file_is_unavailable(paths: ProfilePaths) -> None:
    source = DuckCandles(paths.market_db)
    with pytest.raises(PricesUnavailable, match="no market cache"):
        source("BTC/USDT", "1h", NOW - HOUR, NOW)
    assert not paths.market_db.exists()


def test_rpc_source_pages_backwards_until_start() -> None:
    calls: list[dict[str, object]] = []
    hours = [NOW - HOUR * h for h in range(2500, 0, -1)]

    def fetch(params: dict[str, object]) -> dict[str, Any]:
        calls.append(params)
        end = NOW if "end" not in params else datetime.fromisoformat(str(params["end"]))
        rows = [t for t in hours if t < end][-int(str(params["limit"])) :]
        return {"candles": [{"open_time": t.isoformat(), "close": "100"} for t in rows]}

    rows = RpcCandles(fetch)("BTC/USDT", "1h", NOW - HOUR * 2100, NOW)

    assert len(rows) == 2100
    assert rows[0][0] == NOW - HOUR * 2100
    assert len(calls) == 3
    assert all(c["symbol"] == "BTC/USDT" and c["timeframe"] == "1h" for c in calls)


def test_rpc_source_errors_become_unavailable() -> None:
    def fetch(_params: dict[str, object]) -> dict[str, Any]:
        raise PricesUnavailable("daemon is not running")

    with pytest.raises(PricesUnavailable):
        RpcCandles(fetch)("BTC/USDT", "1h", NOW - HOUR, NOW)


def test_first_available_falls_back_in_order() -> None:
    def broken(
        _symbol: str, _timeframe: str, _start: datetime, _end: datetime
    ) -> list[tuple[datetime, Decimal]]:
        raise PricesUnavailable("locked")

    def working(
        _symbol: str, _timeframe: str, _start: datetime, _end: datetime
    ) -> list[tuple[datetime, Decimal]]:
        return [(NOW - HOUR, D(1))]

    assert FirstAvailable((broken, working))("BTC/USDT", "1h", NOW - HOUR, NOW) == [
        (NOW - HOUR, D(1))
    ]
    with pytest.raises(PricesUnavailable, match="locked"):
        FirstAvailable((broken,))("BTC/USDT", "1h", NOW - HOUR, NOW)


# --- evaluate(profile, ...) ------------------------------------------------------------------


def test_evaluate_reads_profile_journal_registry_and_cache(paths: ProfilePaths) -> None:
    _seed(paths, spaced(25), 102)
    state = db.open_database(paths.state_db, "state")
    try:
        record_trial(state, Trial("momentum", "a" * 64, "", 3, "run", "cli", "x/y"), now=NOW)
    finally:
        state.close()

    result = evaluate("demo", "momentum", now=NOW)

    assert result.trials == 3
    assert result.all is not None
    assert result.all.trials == 3
    assert result.all.trades == 25
    assert not paths.trades_db.with_name("trades.db-journal").exists()


def test_evaluate_unknown_strategy_has_no_windows(paths: ProfilePaths) -> None:
    _seed(paths, spaced(3), 20)

    result = evaluate("demo", "nope", now=NOW)

    assert (result.all, result.recent, result.trials) == (None, None, 1)


def test_journal_read_is_capped_at_max_trades(
    paths: ProfilePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review H1: kerja per evaluasi terbatas (bacaan journal x runs <= MAX_DRAWS di inti)."""
    _seed(paths, spaced(5), 22)
    monkeypatch.setattr(live_significance, "MAX_TRADES", 3)

    conn = _journal(paths)
    try:
        found = load_trades(conn, "momentum", fee_bps=D(10))
    finally:
        conn.close()

    assert len(found.trades) == 3
    assert found.trades[-1].trade.entry_at > found.trades[0].trade.entry_at  # yang terbaru


def test_default_trade_cap_keeps_the_monte_carlo_within_the_draw_budget() -> None:
    from taos.eval.significance import MAX_DRAWS, MIN_RUNS  # noqa: PLC0415

    assert live_significance.MAX_TRADES * MIN_RUNS <= MAX_DRAWS
