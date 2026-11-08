"""R3, R7, R8, R11, R13: validasi, rantai backend, kode final, anggaran waktu, jeda, cache."""

import time
from collections.abc import Mapping
from pathlib import Path

import pytest

from taos.config.secrets import Secrets
from taos.research.channel import Action, Channel, Param
from taos.research.dispatch import CallBudget, ResearchService, ServiceDeps
from taos.research.envelope import Item
from taos.research.errors import ResearchError
from taos.research.fetch import Fetcher
from taos.research.guard import QueryGuard
from taos.research.state import HealthState


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def ok(_args: Mapping[str, object], _call: object) -> list[Item]:
    return [Item("t", "https://x.example/", None, None, "body")]


def failing(code: str, **kw: object):  # type: ignore[no-untyped-def]
    def run(_args: Mapping[str, object], _call: object) -> list[Item]:
        raise ResearchError(code, f"{code} happened", **kw)  # type: ignore[arg-type]

    return run


def _service(tmp_path: Path, *backends, budget: int = 50, timeout_s: float = 5, sensitive=()):  # type: ignore[no-untyped-def]
    action = Action(
        "search", "find", (Param("query", "words", required=True),
                           Param("limit", "max", type="integer", default=5, maximum=20)),
        tuple(backends), timeout_s=timeout_s,
    )  # fmt: skip
    channel = Channel("demo", "demo channel", "builtin", (action,), cache_ttl_s=60)
    clock = Clock()
    deps = ServiceDeps(
        fetcher=Fetcher(),
        secrets=Secrets({"GITHUB_TOKEN": "ghp_supersecretvalue"}),
        state=HealthState(tmp_path / "research_state.json", clock=clock),
        guard=QueryGuard(secrets=["ghp_supersecretvalue"], sensitive=lambda: sensitive),
        budget=CallBudget(budget, 900, clock=clock),
        clock=clock,
    )
    return ResearchService((channel,), deps), clock


def test_success_envelope_marks_items_untrusted(tmp_path: Path) -> None:
    service, _ = _service(tmp_path, ("a", ok))

    data = service.run("demo", "search", {"query": "  btc etf  "}).to_dict()

    assert data["ok"] is True
    assert data["backend"] == "a"
    [item] = data["items"]  # type: ignore[misc]
    assert item["untrusted"] is True
    assert item["source"] == "demo"
    assert item["fetched_at"]
    assert data["error"] is None


@pytest.mark.parametrize(
    ("args", "fragment"),
    [
        ({}, "missing required"),
        ({"query": "   "}, "missing required"),
        ({"query": "x", "extra": 1}, "unknown parameter"),
        ({"query": "x", "limit": True}, "boolean"),
        ({"query": "x", "limit": 2.5}, "whole number"),
        ({"query": "x", "limit": 0}, "between"),
        ({"query": 5}, "must be text"),
    ],
)
def test_bad_input_is_rejected_before_any_backend(
    tmp_path: Path, args: dict[str, object], fragment: str
) -> None:
    calls: list[int] = []

    def spy(_a: Mapping[str, object], _c: object) -> list[Item]:
        calls.append(1)
        return []

    service, _ = _service(tmp_path, ("a", spy))
    data = service.run("demo", "search", args).to_dict()

    assert data["ok"] is False
    assert data["error"]["code"] == "invalid_input"  # type: ignore[index]
    assert fragment in data["error"]["message"]  # type: ignore[index]
    assert calls == []


def test_continuable_error_falls_back_to_next_backend(tmp_path: Path) -> None:
    service, _ = _service(tmp_path, ("a", failing("upstream_error")), ("b", ok))

    data = service.run("demo", "search", {"query": "x"}).to_dict()

    assert data["backend"] == "b"
    outcomes = [a["outcome"] for a in data["meta"]["attempts"]]  # type: ignore[index]
    assert outcomes == ["upstream_error", "ok"]


def test_final_error_stops_the_chain(tmp_path: Path) -> None:
    service, _ = _service(tmp_path, ("a", failing("not_found")), ("b", ok))

    data = service.run("demo", "search", {"query": "x"}).to_dict()

    assert data["ok"] is False
    assert data["error"]["code"] == "not_found"  # type: ignore[index]
    assert len(data["meta"]["attempts"]) == 1  # type: ignore[index]


def test_real_error_beats_setup_required(tmp_path: Path) -> None:
    service, _ = _service(tmp_path, ("a", failing("setup_required")), ("b", failing("timeout")))

    data = service.run("demo", "search", {"query": "x"}).to_dict()

    assert data["error"]["code"] == "timeout"  # type: ignore[index]


def test_failed_backend_is_paused_then_retried_after_ttl(tmp_path: Path) -> None:
    service, clock = _service(tmp_path, ("a", failing("upstream_error")), ("b", ok))
    service.run("demo", "search", {"query": "x"})

    data = service.run("demo", "search", {"query": "y"}).to_dict()
    assert data["meta"]["attempts"][0]["outcome"] == "skipped"  # type: ignore[index]

    clock.now += 121
    data = service.run("demo", "search", {"query": "z"}).to_dict()
    assert data["meta"]["attempts"][0]["outcome"] == "upstream_error"  # type: ignore[index]


def test_rate_limit_locks_the_whole_channel(tmp_path: Path) -> None:
    service, clock = _service(tmp_path, ("a", failing("rate_limited", retry_after_s=30)), ("b", ok))
    first = service.run("demo", "search", {"query": "x"}).to_dict()
    assert first["error"]["code"] == "rate_limited"  # type: ignore[index]

    second = service.run("demo", "search", {"query": "other"}).to_dict()
    assert second["error"]["code"] == "rate_limited"  # type: ignore[index]
    assert second["meta"]["attempts"] == []  # type: ignore[index]

    clock.now += 31
    third = service.run("demo", "search", {"query": "other"}).to_dict()
    assert third["meta"]["attempts"]  # type: ignore[index]  # setelah cooldown dicoba lagi


def test_slow_backend_times_out_within_one_budget(tmp_path: Path) -> None:
    def slow(_a: Mapping[str, object], _c: object) -> list[Item]:
        time.sleep(3)
        return []

    service, _ = _service(tmp_path, ("a", slow), timeout_s=0.1)
    started = time.monotonic()

    data = service.run("demo", "search", {"query": "x"}).to_dict()

    assert data["error"]["code"] == "timeout"  # type: ignore[index]
    assert time.monotonic() - started < 2.5


def test_results_are_cached_and_budget_counts_only_real_calls(tmp_path: Path) -> None:
    calls: list[int] = []

    def counted(a: Mapping[str, object], c: object) -> list[Item]:
        calls.append(1)
        return ok(a, c)

    service, clock = _service(tmp_path, ("a", counted), budget=2)
    assert service.run("demo", "search", {"query": "x"}).ok
    again = service.run("demo", "search", {"query": "x"})
    assert again.cached
    assert service.run("demo", "search", {"query": "y"}).ok
    busy = service.run("demo", "search", {"query": "z"}).to_dict()
    assert busy["error"]["code"] == "busy"  # type: ignore[index]
    assert len(calls) == 2
    clock.now += 901  # TTL cache dan jendela anggaran lewat
    assert not service.run("demo", "search", {"query": "x"}).cached


@pytest.mark.parametrize(
    "query",
    [
        "is ghp_supersecretvalue valid",
        "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
        "should I add to my position in BTC",
        "BTC 0.09708 stop",
    ],
)
def test_queries_never_leak_secrets_or_positions(tmp_path: Path, query: str) -> None:
    service, _ = _service(tmp_path, ("a", ok), sensitive=("0.09708",))

    data = service.run("demo", "search", {"query": query}).to_dict()

    assert data["error"]["code"] == "invalid_input"  # type: ignore[index]


def test_state_file_keeps_only_diagnostics(tmp_path: Path) -> None:
    service, _ = _service(
        tmp_path,
        (
            "a",
            failing(
                "upstream_error",
            ),
        ),
        ("b", ok),
    )
    service.run("demo", "search", {"query": "very private query words"})

    text = (tmp_path / "research_state.json").read_text()
    assert "private" not in text
    assert (tmp_path / "research_state.json").stat().st_mode & 0o777 == 0o600


def test_error_messages_are_scrubbed(tmp_path: Path) -> None:
    def leaking(_a: Mapping[str, object], _c: object) -> list[Item]:
        raise ResearchError("upstream_error", "GET https://u:p4ss@h.example/?api_key=abc failed")

    service, _ = _service(tmp_path, ("a", leaking))
    message = service.run("demo", "search", {"query": "x"}).to_dict()["error"]["message"]  # type: ignore[index]
    assert "p4ss" not in message
    assert "abc" not in message


def test_stuck_workers_are_capped() -> None:
    import threading  # noqa: PLC0415

    from taos.research import dispatch  # noqa: PLC0415

    release = threading.Event()

    def stuck(_a: Mapping[str, object], _c: object) -> list[Item]:
        release.wait(5)
        return []

    workers = threading.BoundedSemaphore(dispatch.MAX_LIVE_WORKERS)
    codes: list[str] = []
    try:
        for _ in range(dispatch.MAX_LIVE_WORKERS + 1):
            try:
                dispatch._with_deadline(stuck, {}, None, 0.05, workers)  # type: ignore[arg-type]
            except ResearchError as exc:
                codes.append(exc.code)
    finally:
        release.set()
    assert codes == ["timeout"] * dispatch.MAX_LIVE_WORKERS + ["busy"]


def test_cache_has_a_size_cap(tmp_path: Path) -> None:
    from taos.research import dispatch  # noqa: PLC0415

    service, _ = _service(tmp_path, ("a", ok), budget=10_000)
    for i in range(dispatch.MAX_CACHE_ENTRIES + 20):
        service.run("demo", "search", {"query": f"q{i}"})
    assert len(service._cache) <= dispatch.MAX_CACHE_ENTRIES
