import json
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.llm.types import ToolCall
from taos.obs import logging as obs_logging
from taos.tools.dispatch import Allow, Block, Dispatcher, ToolResult
from taos.tools.registry import ToolEntry, ToolRegistry
from taos.tools.results import MAX_ERROR_BYTES

SECRET = "sk-registered-secret-value-0000001"
TEXT_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string", "maxLength": 50}},
    "required": ["text"],
}


def _registry(**extra: ToolEntry) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        ToolEntry(
            name="echo",
            toolset="debug",
            description="echo",
            schema=TEXT_SCHEMA,
            handler=lambda text: {"text": text},
        )
    )
    for entry in extra.values():
        registry.register(entry)
    return registry


def _entry(name: str, handler: Any, **kwargs: Any) -> ToolEntry:
    return ToolEntry(
        name=name,
        toolset="debug",
        description=name,
        schema=kwargs.pop("schema", {"type": "object"}),
        handler=handler,
        **kwargs,
    )


def _dispatch(call: ToolCall, registry: ToolRegistry | None = None, **kwargs: Any) -> ToolResult:
    view = (registry or _registry()).view(["debug"])
    return Dispatcher(view, **kwargs).dispatch(call)


def _payload(result: ToolResult) -> dict[str, Any]:
    return json.loads(result.content)


def test_successful_call_is_wrapped() -> None:
    result = _dispatch(ToolCall(id="c1", name="echo", arguments={"text": "hi"}))

    assert result.status == "succeeded"
    assert result.ok
    assert result.call_id == "c1"
    assert _payload(result) == {"ok": True, "data": {"text": "hi"}, "untrusted": False}


def test_unknown_tool_is_an_error_result() -> None:
    result = _dispatch(ToolCall(id="c1", name="nope"))

    assert result.status == "failed"
    assert "unknown tool" in _payload(result)["error"]


def test_tool_outside_view_is_unknown() -> None:
    registry = _registry(price=ToolEntry("price", "market", "p", {"type": "object"}, lambda: 1))

    result = _dispatch(ToolCall(id="c1", name="price"), registry)

    assert "unknown tool" in _payload(result)["error"]


def test_parse_error_from_model_is_reported() -> None:
    result = _dispatch(ToolCall(id="c1", name="echo", parse_error="arguments are not valid JSON"))

    assert result.status == "failed"
    assert "not valid JSON" in _payload(result)["error"]


@pytest.mark.parametrize("arguments", [{}, {"text": 5}, {"text": "x" * 51}])
def test_invalid_arguments_never_reach_handler(arguments: dict[str, object]) -> None:
    called: list[int] = []
    registry = ToolRegistry()
    registry.register(
        ToolEntry("echo", "debug", "e", TEXT_SCHEMA, lambda text: called.append(1) or text)
    )

    result = _dispatch(ToolCall(id="c1", name="echo", arguments=arguments), registry)

    assert result.status == "failed"
    assert "invalid arguments" in _payload(result)["error"]
    assert called == []


def test_undeclared_arguments_are_not_passed_to_handler() -> None:
    result = _dispatch(ToolCall(id="c1", name="echo", arguments={"text": "a", "extra": "b"}))

    assert result.status == "succeeded"
    assert _payload(result)["data"] == {"text": "a"}


def test_pre_hook_can_block() -> None:
    result = _dispatch(
        ToolCall(id="c1", name="echo", arguments={"text": "hi"}),
        pre_hooks=[lambda _call, _entry: Block("not allowed now")],
    )

    assert result.status == "blocked"
    assert "not allowed now" in _payload(result)["error"]


def test_failing_pre_hook_blocks() -> None:
    def broken(_call: ToolCall, _entry: ToolEntry) -> Allow:
        raise RuntimeError("hook crashed")

    called: list[int] = []
    registry = _registry(spy=_entry("spy", lambda: called.append(1)))

    result = _dispatch(ToolCall(id="c1", name="spy"), registry, pre_hooks=[broken])

    assert result.status == "blocked"
    assert called == []


def test_allowing_hooks_let_call_through() -> None:
    result = _dispatch(
        ToolCall(id="c1", name="echo", arguments={"text": "hi"}),
        pre_hooks=[lambda _c, _e: Allow(), lambda _c, _e: Allow()],
    )

    assert result.ok


def test_post_hook_sees_result_and_its_failure_is_ignored() -> None:
    seen: list[ToolResult] = []

    def broken(_call: ToolCall, _entry: ToolEntry, _result: ToolResult) -> None:
        raise RuntimeError("audit down")

    result = _dispatch(
        ToolCall(id="c1", name="echo", arguments={"text": "hi"}),
        post_hooks=[lambda _c, _e, r: seen.append(r), broken],
    )

    assert result.ok
    assert seen == [result]


def test_handler_exception_becomes_sanitised_error() -> None:
    obs_logging.register_secret(SECRET)
    home = str(Path.home())

    def boom() -> None:
        raise ValueError(f"failed with {SECRET} in {home}/private/file.txt")

    result = _dispatch(ToolCall(id="c1", name="boom"), _registry(boom=_entry("boom", boom)))

    payload = _payload(result)
    assert result.status == "failed"
    assert SECRET not in result.content
    assert home not in result.content
    assert "~/private/file.txt" in payload["error"]
    assert "Traceback" not in result.content
    assert len(result.content.encode()) <= MAX_ERROR_BYTES


def test_huge_error_message_is_capped() -> None:
    def boom() -> None:
        raise RuntimeError("x" * 50_000)

    result = _dispatch(ToolCall(id="c1", name="boom"), _registry(boom=_entry("boom", boom)))

    assert len(result.content.encode()) <= MAX_ERROR_BYTES
    json.loads(result.content)


def test_timeout() -> None:
    release = threading.Event()

    def slow() -> str:
        release.wait(5)
        return "late"

    registry = _registry(slow=_entry("slow", slow, timeout_s=0.1))
    started = time.monotonic()

    result = _dispatch(ToolCall(id="c1", name="slow"), registry)
    release.set()

    assert result.status == "failed"
    assert "timed out" in _payload(result)["error"]
    assert time.monotonic() - started < 2


def test_registered_secret_in_result_is_redacted() -> None:
    obs_logging.register_secret(SECRET)

    result = _dispatch(ToolCall(id="c1", name="echo", arguments={"text": SECRET[:40]}))

    assert SECRET not in result.content


def test_large_result_is_truncated() -> None:
    registry = _registry(big=_entry("big", lambda: "y " * 50_000, max_result_bytes=1000))

    result = _dispatch(ToolCall(id="c1", name="big"), registry)

    payload = _payload(result)
    assert len(result.content.encode()) <= 1000
    assert payload["truncated"] is True
    assert payload["ok"] is True


def test_untrusted_output_is_marked() -> None:
    registry = _registry(news=_entry("news", lambda: "headline", untrusted_output=True))

    assert _payload(_dispatch(ToolCall(id="c1", name="news"), registry))["untrusted"] is True


def test_non_json_values_are_serialised() -> None:
    registry = _registry(price=_entry("price", lambda: {"price": Decimal("0.1")}))

    assert _payload(_dispatch(ToolCall(id="c1", name="price"), registry))["data"] == {
        "price": "0.1"
    }


def test_unavailable_tool_is_an_error() -> None:
    state = {"up": True}
    registry = _registry(net=_entry("net", lambda: 1, availability_check=lambda: state["up"]))
    view = registry.view(["debug"], clock=iter(range(0, 1000, 31)).__next__)
    state["up"] = False

    result = Dispatcher(view).dispatch(ToolCall(id="c1", name="net"))

    assert result.status == "failed"
    assert "unavailable" in _payload(result)["error"]


def test_handler_sees_session_context() -> None:
    registry = _registry(who=_entry("who", obs_logging.current_session_id))

    with obs_logging.session_context("sess-42"):
        result = _dispatch(ToolCall(id="c1", name="who"), registry)

    assert _payload(result)["data"] == "sess-42"
