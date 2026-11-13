"""Q1 §3.2 (B64): evaluasi promosi membawa signifikansi live dan peringatan "mirip acak".

Peringatan tetap peringatan (FR-EVAL-04): syarat promosi dan gerbang checklist U5 tidak berubah.
"""

from datetime import timedelta
from decimal import Decimal

from taos.promote_eval import EvalRequest, evaluate, render_evaluation
from taos.promotion.view import _evaluation  # pyright: ignore[reportPrivateUsage]
from tests.integration.sigseed import (
    NOW,
    alternating,
    make_sig_profile,
    seed_candles,
    seed_trades,
    spaced,
    start_for,
)

D = Decimal
RANDOM_WARNING = "momentum: results so far are indistinguishable from random entries (p_adj="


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
