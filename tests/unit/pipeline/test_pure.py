"""Bagian murni papan: DAG, pemutus sirkuit, codec, kesiapan, template."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.pipeline import breaker as brk
from taos.pipeline.codec import CodecError, dumps, loads, stamp
from taos.pipeline.dag import DagError, check_dag
from taos.pipeline.settle import readiness
from taos.pipeline.template import BUILTIN, TemplateError, expand, parse_template

NOW = datetime(2026, 11, 11, 8, tzinfo=UTC)
POLICY = brk.BreakerPolicy(3, timedelta(minutes=15), timedelta(minutes=10))


def test_topological_order() -> None:
    assert check_dag({"c": ["a", "b"], "a": [], "b": ["a"]}) == ("a", "b", "c")


@pytest.mark.parametrize(
    "edges",
    [{"a": ["b"], "b": ["a"]}, {"a": ["c"], "b": ["a"], "c": ["b"]}, {"a": ["a"]}],
)
def test_cycles_are_rejected(edges: dict[str, list[str]]) -> None:
    with pytest.raises(DagError):
        check_dag(edges)


def test_breaker_cycle() -> None:
    state = brk.BreakerState("x")
    for _ in range(2):
        state = brk.on_failure(state, NOW, POLICY)
    assert state.state == "closed"
    state = brk.on_failure(state, NOW, POLICY)
    assert state.state == "open"
    assert brk.admit(state, NOW + timedelta(minutes=9))[0] is False
    allowed, probe = brk.admit(state, NOW + timedelta(minutes=10))
    assert allowed
    assert probe.state == "half_open"
    assert brk.admit(probe, NOW)[0] is False
    assert brk.admit(brk.on_release(probe), NOW)[0] is True
    assert brk.on_success(probe) == brk.BreakerState("x")


def test_success_resets_consecutive_failures() -> None:
    state = brk.on_failure(brk.on_failure(brk.BreakerState("x"), NOW, POLICY), NOW, POLICY)
    state = brk.on_failure(brk.on_success(state), NOW, POLICY)
    assert state.state == "closed"
    assert state.failures == 1


def test_codec_keeps_decimal_text_and_refuses_float() -> None:
    assert loads(dumps({"p": Decimal("0.10"), "n": [Decimal(1)]})) == {"p": "0.10", "n": ["1"]}
    assert loads('{"x": 0.1}') == {"x": Decimal("0.1")}
    with pytest.raises(CodecError):
        dumps({"nested": {"x": [0.1]}})


def test_stamp_sorts_as_text() -> None:
    a, b = NOW, NOW + timedelta(microseconds=1)
    assert stamp(a) < stamp(b)
    assert stamp(a).endswith(".000000+00:00")


@pytest.mark.parametrize(
    ("statuses", "tolerate", "expected"),
    [
        (["done", "done"], False, "ready"),
        (["done", "ready"], False, None),
        (["done", "failed"], False, "blocked"),
        (["done", "failed"], True, "ready"),
        (["claimed", "failed"], True, None),
        (["failed", "blocked"], True, "blocked"),
        (["cancelled", "pending"], False, "blocked"),
    ],
)
def test_readiness(statuses: list[str], tolerate: bool, expected: str | None) -> None:
    assert readiness(statuses, tolerate_failed=tolerate) == expected


def test_builtin_template_expands_to_scan_briefs_synthesis() -> None:
    specs = expand(parse_template(BUILTIN["scan-brief"]))

    assert [(s.key, s.kind, s.after) for s in specs] == [
        ("scan", "market_scan", ()),
        ("ta1", "analyst_brief", ("scan",)),
        ("ta2", "analyst_brief", ("scan",)),
        ("final", "synthesis", ("ta1", "ta2")),
    ]
    assert specs[-1].tolerate_failed
    assert specs[0].payload["top"] == 2
    assert specs[0].payload["timeframe"] == "1h"  # default dinormalisasi oleh validasi


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"tasks": []}, "tasks"),
        ({"tasks": [{"key": "a", "kind": "trade"}]}, "kind"),
        ({"tasks": [{"key": "a", "kind": "market_scan", "after": ["a"]}]}, "itself"),
        (
            {"tasks": [
                {"key": "a", "kind": "market_scan", "after": ["b"]},
                {"key": "b", "kind": "market_scan", "after": ["a"]},
            ]},
            "cycle",
        ),
        ({"tasks": [{"key": "a", "kind": "market_scan", "payload": {"top": 99}}]}, "top"),
        ({"tasks": [{"key": "a", "kind": "analyst_brief", "payload": {"role": "x"}}]}, "role"),
        (
            {"tasks": [{"key": "a", "kind": "analyst_brief",
                        "payload": {"role": "macro_news", "symbol": "BTC/USDT"}}]},
            "topic",
        ),
        ({"tasks": [{"key": "a", "kind": "synthesis", "payload": {"order": "buy"}}]}, "order"),
    ],
)  # fmt: skip
def test_invalid_templates_are_rejected(raw: object, message: str) -> None:
    with pytest.raises(TemplateError, match=message):
        parse_template(raw)
