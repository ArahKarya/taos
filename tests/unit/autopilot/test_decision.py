"""A1 §2.3: keluaran model JSON ketat; apa pun yang cacat = tidak ada aksi."""

from decimal import Decimal

import pytest

from taos.autopilot.decision import DecisionError, parse_decision

GOOD = (
    '{"actions": [{"action": "tune", "strategy": "ema-trend",'
    ' "params": {"stop.mult": 1.5}, "reason": "tighter stop"},'
    ' {"action": "hold", "reason": "wait"}], "summary": "one tune"}'
)


def test_valid_output_is_parsed_with_decimals() -> None:
    decision = parse_decision(GOOD)

    assert decision.summary == "one tune"
    assert [p.action for p in decision.proposals] == ["tune", "hold"]
    params = decision.proposals[0].get("params")
    assert params == {"stop.mult": Decimal("1.5")}
    assert not isinstance(next(iter(dict(params).values())), float)  # type: ignore[arg-type]


def test_a_single_json_code_fence_is_tolerated() -> None:
    assert parse_decision(f"```json\n{GOOD}\n```").summary == "one tune"


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "",
        "[]",
        '{"actions": []}',
        '{"actions": [], "summary": "x", "extra": 1}',
        '{"actions": {}, "summary": "x"}',
        '{"actions": [], "summary": 5}',
        '{"actions": [], "summary": "' + "x" * 601 + '"}',
        '{"actions": [1], "summary": "x"}',
        '{"actions": [{"strategy": "a"}], "summary": "x"}',
        '{"actions": [{"action": ""}], "summary": "x"}',
        '{"actions": [{"action": "hold", "reason": "a"}, {"action": "hold", "reason": "b"},'
        ' {"action": "hold", "reason": "c"}, {"action": "hold", "reason": "d"}], "summary": "x"}',
        '{"actions": [], "summary": "x", "summary": "y"}',
        '{"actions": [{"action": "tune", "params": {"stop.mult": NaN}}], "summary": "x"}',
        'Sure! {"actions": [], "summary": "x"}',
        "x" * 20_000,
    ],
)
def test_malformed_output_means_no_actions(text: str) -> None:
    with pytest.raises(DecisionError):
        parse_decision(text)
