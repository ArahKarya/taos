"""Ekor log lewat `/api/v1/stream?logs=<p>` (U2, B59): validasi sebelum stream, redaksi, kuota."""

import json
import threading
import time
from collections.abc import Iterator

import httpx
import pytest

from taos.config.profile import ProfilePaths
from taos.dashboard.app import DashboardApp
from taos.dashboard.daemon import DaemonReader
from taos.dashboard.server import make_server
from taos.dashboard.stream import StreamSettings
from tests.integration.dashboard.api_seed import fake_daemon
from tests.integration.dashboard.seed import TOKEN, make_profile
from tests.integration.dashboard.test_server import OTHER_TOKEN
from tests.integration.dashboard.u2_seed import LEAKS, PLANTED, seed_u2

AUTH = {"Authorization": f"Bearer {TOKEN}"}
NEW = f"2026-11-11 12:00:01,000 ERROR taos.oms [-] late {PLANTED}\n"
NOISE = "2026-11-11 12:00:02,000 INFO taos.scheduler [-] tick\n"


def _events(raw: str) -> list[tuple[str, dict[str, object]]]:
    found: list[tuple[str, dict[str, object]]] = []
    for block in raw.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            found.append((lines["event"], json.loads(lines["data"])))
    return found


@pytest.fixture
def served() -> Iterator[tuple[str, ProfilePaths]]:
    paths = make_profile("demo")
    seed_u2(paths)
    make_profile("other", token=OTHER_TOKEN)
    settings = StreamSettings(interval_s=1, heartbeat_s=1, max_duration_s=3, max_streams=2,
                              max_streams_per_ip=2)  # fmt: skip
    app = DashboardApp.create(("demo", "other"), stream=settings,
                              daemon=DaemonReader(caller=fake_daemon()))  # fmt: skip
    srv = make_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", paths
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def _append_soon(paths: ProfilePaths, text: str, delay: float = 0.5) -> threading.Thread:
    def write() -> None:
        time.sleep(delay)
        with (paths.logs / "taos.log").open("a", encoding="utf-8") as handle:
            handle.write(text)

    thread = threading.Thread(target=write)
    thread.start()
    return thread


def test_stream_tails_new_log_records_redacted(served: tuple[str, ProfilePaths]) -> None:
    url, paths = served
    writer = _append_soon(paths, NEW + NOISE)
    with httpx.stream("GET", f"{url}/api/v1/stream?logs=demo&level=error", headers=AUTH,
                      timeout=10) as response:  # fmt: skip
        raw = "".join(response.iter_text())
    writer.join()

    events = _events(raw)
    assert events[0] == ("hello", {"profiles": ["demo"], "interval_s": 1, "heartbeat_s": 1,
                                   "max_duration_s": 3, "logs": "demo"})  # fmt: skip
    logs = [data for name, data in events if name == "log"]
    lines = [line for batch in logs for line in batch["lines"]]  # type: ignore[union-attr]
    assert [line["level"] for line in lines] == ["ERROR"]  # type: ignore[index]
    assert all(batch["profile"] == "demo" for batch in logs)
    for leaked in LEAKS:
        assert leaked not in raw
    assert "fell back to rest" not in raw  # backlog lama tidak dikirim ulang
    assert events[-1] == ("bye", {"reason": "max_duration"})


def test_stream_without_logs_param_is_unchanged(served: tuple[str, ProfilePaths]) -> None:
    url, paths = served
    writer = _append_soon(paths, NEW)
    with httpx.stream("GET", f"{url}/api/v1/stream", headers=AUTH, timeout=10) as response:
        raw = "".join(response.iter_text())
    writer.join()

    names = [name for name, _ in _events(raw)]
    assert "log" not in names
    assert _events(raw)[0][1]["logs"] is None


@pytest.mark.parametrize("profile", ["other", "nope", "..", "demo/../other"])
def test_stream_logs_of_invisible_profile_is_404(
    served: tuple[str, ProfilePaths], profile: str
) -> None:
    url, _paths = served
    response = httpx.get(f"{url}/api/v1/stream", params={"logs": profile}, headers=AUTH)
    unknown = httpx.get(f"{url}/api/v1/stream", params={"logs": "nope"}, headers=AUTH)

    assert response.status_code == 404
    assert response.content == unknown.content


@pytest.mark.parametrize("params", [{"level": "loud"}, {"source": "A B"}, {"q": "x" * 101}])
def test_stream_logs_bad_filter_is_400_before_stream(
    served: tuple[str, ProfilePaths], params: dict[str, str]
) -> None:
    url, _paths = served
    response = httpx.get(f"{url}/api/v1/stream", params={"logs": "demo", **params}, headers=AUTH)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"


def test_stream_logs_needs_auth(served: tuple[str, ProfilePaths]) -> None:
    url, _paths = served

    assert httpx.get(f"{url}/api/v1/stream?logs=demo").status_code == 401
