"""Q1 §3.2 (B64): evaluasi promosi membawa signifikansi live dan peringatan "mirip acak".

Peringatan tetap peringatan (FR-EVAL-04): syarat promosi dan gerbang checklist U5 tidak berubah.
"""

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any, NoReturn

import pytest

from taos.config.profile import profile_paths
from taos.eval import live_significance as ls
from taos.eval import significance_cache as sig_cache
from taos.eval.live_significance import LiveSignificance
from taos.eval.trials import Trial, record_trial
from taos.journal import db
from taos.promote_eval import (
    EvalRequest,
    clear_significance_cache,
    evaluate,
    render_evaluation,
)
from taos.promotion.view import _evaluation  # pyright: ignore[reportPrivateUsage]
from tests.integration.sigseed import (
    NOW,
    SeedTrade,
    alternating,
    make_sig_profile,
    seed_candles,
    seed_trades,
    spaced,
    start_for,
)

D = Decimal
RANDOM_WARNING = "momentum: results so far are indistinguishable from random entries (p_adj="


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    clear_significance_cache()
    yield
    clear_significance_cache()


def _evaluate():  # type: ignore[no-untyped-def]
    request = EvalRequest("demo", since=NOW - timedelta(days=30), until=NOW, baselines=False)
    return evaluate(request)


def _losing_timing() -> None:
    """Long di puncak (105), keluar di lembah (100): jauh lebih buruk dari entry acak."""
    paths = make_sig_profile(mode="llm_filter")
    closes = alternating(102)
    seed_candles(paths, closes, start=start_for(102))
    seed_trades(paths, closes, spaced(25, offset=1), start=start_for(102))


def _perfect_timing(count: int = 25) -> None:
    paths = make_sig_profile()
    closes = alternating(4 * count + 2)
    seed_candles(paths, closes, start=start_for(4 * count + 2))
    seed_trades(paths, closes, spaced(count), start=start_for(4 * count + 2))


def test_random_like_strategy_gets_the_warning() -> None:
    _losing_timing()

    (line,) = _evaluate().strategies

    assert line.significance is not None
    assert line.significance.all is not None
    assert line.significance.all.status == "random_like"
    assert line.significance.all.episodes >= 20
    assert line.significance_warning is not None
    assert line.significance_warning.startswith(RANDOM_WARNING)
    assert line.significance_warning.endswith("); consider more paper time before promoting.")
    assert line.significance_warning in line.warnings


def test_warning_is_printed_with_the_other_warnings() -> None:
    _losing_timing()

    text = render_evaluation(_evaluate())

    warned = [t for t in text if t.startswith(f"WARNING: {RANDOM_WARNING}")]
    assert len(warned) == 1
    assert warned[0].endswith("Promotion rules are unchanged.")
    assert any(t.strip().startswith("Edge vs random · momentum · all") for t in text)


def test_strong_strategy_has_no_significance_warning() -> None:
    _perfect_timing()

    (line,) = _evaluate().strategies

    assert line.significance is not None
    assert line.significance.all is not None
    assert line.significance.all.status == "strong"
    assert line.significance_warning is None
    assert line.warnings == ()  # decision_mode script: tidak ada peringatan baseline juga


def test_too_few_episodes_never_warn() -> None:
    count = 5
    paths = make_sig_profile()
    closes = alternating(4 * count + 2)
    seed_candles(paths, closes, start=start_for(4 * count + 2))
    seed_trades(paths, closes, spaced(count, offset=1), start=start_for(4 * count + 2))

    (line,) = _evaluate().strategies

    assert line.significance is not None
    assert line.significance.all is not None
    assert line.significance.all.status == "insufficient"
    assert line.significance_warning is None


def test_promotion_view_payload_carries_significance_and_warning() -> None:
    _losing_timing()

    payload = _evaluation(_evaluate())

    assert payload is not None
    (strategy,) = payload["strategies"]  # type: ignore[misc]
    assert strategy["significance_warning"].startswith(RANDOM_WARNING)  # type: ignore[index]
    block = strategy["significance"]  # type: ignore[index]
    assert set(block) == {"all", "recent", "trials", "computed_at"}
    assert block["all"]["status"] == "random_like"
    # Peringatan baseline LLM yang sudah ada tetap di `warning` (bentuk U5 lama tidak berubah).
    assert strategy["warning"].startswith("momentum (llm_filter): cannot confirm")  # type: ignore[index]


# --- review M5: bug Q1 tidak boleh mematahkan penilaian promosi ----------------------------


def test_unexpected_significance_error_never_breaks_the_evaluation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _losing_timing()

    def broken(*_a: object, **_kw: object) -> NoReturn:
        raise KeyError("boom")

    monkeypatch.setattr(ls, "evaluate", broken)

    (line,) = _evaluate().strategies

    assert line.significance is None
    assert line.significance_warning is None
    assert any("edge vs random unavailable: KeyError" in n for n in line.report.notes)
    # Peringatan baseline LLM (bukan Q1) tetap ada.
    assert line.warning is not None


# --- review H1: daemon tidak menghitung ulang Monte Carlo di tiap bacaan checklist ----------


def _counting(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    real = ls.evaluate

    def counting(*args: Any, **kwargs: Any) -> Any:
        calls.append(str(args[1]))
        return real(*args, **kwargs)

    monkeypatch.setattr(ls, "evaluate", counting)
    return calls


def test_repeated_evaluations_reuse_the_cached_significance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _losing_timing()
    calls = _counting(monkeypatch)

    first = _evaluate().strategies[0].significance
    second = _evaluate().strategies[0].significance

    assert calls == ["momentum"]
    assert first == second


def test_new_closed_trade_or_trial_recomputes(monkeypatch: pytest.MonkeyPatch) -> None:
    _losing_timing()
    calls = _counting(monkeypatch)
    _evaluate()
    paths = profile_paths("demo")
    closes = alternating(102)
    seed_trades(paths, closes, [SeedTrade(99)], start=start_for(102))
    _evaluate()
    conn = db.open_database(paths.state_db, "state")
    try:
        record_trial(conn, Trial("momentum", "c" * 64, "", 3, "run", "cli", "x/y"), now=NOW)
    finally:
        conn.close()
    third = _evaluate().strategies[0].significance

    assert calls == ["momentum"] * 3
    assert third is not None
    assert third.trials == 3


def test_incomplete_result_is_cached_only_briefly(monkeypatch: pytest.MonkeyPatch) -> None:
    _losing_timing()
    calls: list[str] = []

    def incomplete(_profile: str, name: str, **_kw: object) -> LiveSignificance:
        calls.append(name)
        return LiveSignificance(None, None, 1, NOW, complete=False)  # harga tak terbaca

    monkeypatch.setattr(ls, "evaluate", incomplete)
    clock = [1000.0]
    monkeypatch.setattr(sig_cache, "_monotonic", lambda: clock[0])

    _evaluate()
    _evaluate()
    clock[0] += sig_cache.INCOMPLETE_TTL_S + 1
    _evaluate()

    assert calls == ["momentum", "momentum"]


def test_cache_is_bounded() -> None:
    cache: sig_cache.ResultCache[int, str] = sig_cache.ResultCache(3)
    for i in range(10):
        cache.put(i, str(i), complete=True)

    assert len(cache) == 3
    assert cache.get(0) is None
    assert cache.get(9) == "9"
