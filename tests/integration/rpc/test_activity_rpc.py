"""Monitor Live: metode baca `activity` di socket UI daemon (cincin aktivitas, kursor)."""

import shutil
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path

import pytest

from taos.config.profile import ProfilePaths
from taos.obs import activity
from taos.rpc.client import RemoteError, call
from taos.rpc.server import READ_METHODS, ui_socket_path
from taos.run import serve_ui_rpc
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.rpc.test_rpc import _profile
from tests.integration.test_operator import FakeSource


@pytest.fixture(autouse=True)
def _short_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = Path(tempfile.mkdtemp(prefix="t", dir="/tmp"))
    monkeypatch.setenv("TAOS_HOME", str(home))
    yield home
    shutil.rmtree(home, ignore_errors=True)


@pytest.fixture
def served() -> Iterator[ProfilePaths]:
    paths = _profile()
    runtime: TradingRuntime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    with ExitStack() as stack:
        stack.callback(runtime.close)
        assert serve_ui_rpc(paths, runtime, stack, lambda _line: None) is not None
        yield paths


def test_activity_is_a_limited_read_method() -> None:
    assert "activity" in READ_METHODS


def test_activity_over_the_ui_socket_with_cursor(served: ProfilePaths) -> None:
    activity.point("data", "candles", "ok", symbol="BTC/USDT", count=3)
    span = activity.start("llm", "autopilot", model="m-1", prompt_tokens=10)

    first = call(ui_socket_path(served), "activity", {"limit": 50})
    assert [e["kind"] for e in first["events"]] == ["data", "llm"]
    assert [r["name"] for r in first["running"]] == ["autopilot"]
    boot, last = first["boot"], first["last"]

    activity.end(span, "ok", input_tokens=11)
    later = call(ui_socket_path(served), "activity", {"after": last, "boot": boot, "limit": 50})
    assert [(e["phase"], e["status"]) for e in later["events"]] == [("end", "ok")]
    assert later["running"] == []
    assert later["reset"] is False


@pytest.mark.parametrize(
    "params",
    [{"after": -1}, {"after": "3"}, {"after": True}, {"limit": 0}, {"limit": 201},
     {"boot": "x y"}, {"boot": 5}],
)  # fmt: skip
def test_activity_rejects_bad_parameters(served: ProfilePaths, params: dict[str, object]) -> None:
    with pytest.raises(RemoteError):
        call(ui_socket_path(served), "activity", params)
