"""Monitor Live: setiap panggilan LLM = span `llm` (tugas, model, token, durasi), tanpa teks."""

import pytest

from taos.llm.client import LlmClient, Route
from taos.llm.types import Message, PermanentLlmError, TransientLlmError
from taos.obs import activity
from tests.unit.llm.test_client import FakeTransport, _response

PLANTED = "PLANTED-PROMPT secret strategy notes"


def _client(primary: FakeTransport, fallback: FakeTransport | None = None) -> LlmClient:
    backup = Route("openai_compat", fallback, "backup") if fallback else None
    return LlmClient(primary=Route("anthropic", primary, "cc/claude-sonnet-5-5"), fallback=backup)


def _events(rec: activity.Recorder) -> list[dict[str, object]]:
    return rec.snapshot(after=None, limit=200)["events"]  # type: ignore[return-value]


def test_llm_call_is_a_span_with_task_model_and_tokens(
    activity_ring: activity.Recorder,
) -> None:
    client = _client(FakeTransport(_response(f"answer {PLANTED}", tokens=1200)))

    with activity.task("autopilot"):
        client.complete(system="S" * 400, messages=(Message("user", PLANTED * 10),))

    start, end = _events(activity_ring)
    assert (start["kind"], start["name"], start["phase"]) == ("llm", "autopilot", "start")
    assert start["attrs"]["model"] == "cc/claude-sonnet-5-5"  # type: ignore[index]
    assert start["attrs"]["prompt_tokens"] > 100  # type: ignore[index, operator]
    assert end["status"] == "ok"
    assert end["attrs"] == {"input_tokens": 1200, "output_tokens": 0, "fallback": False}
    assert "PLANTED" not in repr(activity_ring.snapshot(after=None, limit=200))


def test_failed_llm_call_records_the_error_type_only(activity_ring: activity.Recorder) -> None:
    client = _client(FakeTransport(PermanentLlmError(f"bad request: {PLANTED}")))

    with pytest.raises(PermanentLlmError):
        client.complete(system="S", messages=(Message("user", "hi"),))

    end = _events(activity_ring)[-1]
    assert (end["status"], end["attrs"]) == ("error", {"error": "PermanentLlmError"})
    assert "PLANTED" not in repr(activity_ring.snapshot(after=None, limit=200))


def test_fallback_is_its_own_span(activity_ring: activity.Recorder) -> None:
    client = _client(FakeTransport(TransientLlmError("down")), FakeTransport(_response()))

    client.complete(system="S", messages=(Message("user", "hi"),))

    ends = [e for e in _events(activity_ring) if e["phase"] == "end"]
    assert [e["status"] for e in ends] == ["error", "ok"]
    assert ends[1]["attrs"]["fallback"] is True  # type: ignore[index]


def test_broken_recorder_never_breaks_the_llm_call(activity_ring: activity.Recorder) -> None:
    """Sabotase: perekam rusak total; panggilan LLM tetap mengembalikan jawabannya."""
    activity_ring._events = None  # type: ignore[assignment]
    client = _client(FakeTransport(_response("fine")))

    result = client.complete(system="S", messages=(Message("user", "hi"),))

    assert result.response.content == "fine"
