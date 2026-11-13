"""B65 §2: transport CDP lewat pipe (pembingkaian NUL, tenggat, event) dengan pipe palsu."""

import contextlib
import fcntl
import json
import os
import resource
import threading
import time
from collections.abc import Iterator

import pytest

from taos.research.browser.cdp import MAX_MESSAGE_BYTES, CdpClient, PipeTransport
from taos.research.errors import ResearchError


class FakeBrowser:
    """Ujung 'browser' dari dua pipe: membaca perintah, menulis balasan/event."""

    def __init__(self) -> None:
        self.cmd_r, self.cmd_w = os.pipe()  # TAOS menulis, browser membaca
        self.resp_r, self.resp_w = os.pipe()  # browser menulis, TAOS membaca
        self.transport = PipeTransport(self.resp_r, self.cmd_w)

    def write(self, raw: bytes) -> None:
        os.write(self.resp_w, raw)

    def reply(self, message: dict[str, object]) -> None:
        self.write(json.dumps(message).encode() + b"\0")

    def read_commands(self) -> list[dict[str, object]]:
        data = b""
        os.set_blocking(self.cmd_r, False)
        while True:
            try:
                chunk = os.read(self.cmd_r, 65536)
            except BlockingIOError:
                break
            if not chunk:
                break
            data += chunk
        assert data.endswith(b"\0")
        return [json.loads(part) for part in data.split(b"\0") if part]

    def close(self) -> None:
        self.transport.close()
        for fd in (self.cmd_r, self.resp_w):
            with contextlib.suppress(OSError):
                os.close(fd)


@pytest.fixture
def fake() -> Iterator[FakeBrowser]:
    browser = FakeBrowser()
    yield browser
    browser.close()


def test_send_writes_one_nul_terminated_json_message(fake: FakeBrowser) -> None:
    fake.transport.send({"id": 1, "method": "Browser.getVersion"})
    fake.transport.send({"id": 2, "method": "Target.getTargets", "params": {}})

    commands = fake.read_commands()

    assert commands == [
        {"id": 1, "method": "Browser.getVersion"},
        {"id": 2, "method": "Target.getTargets", "params": {}},
    ]


def test_receive_reassembles_messages_split_across_reads(fake: FakeBrowser) -> None:
    raw = json.dumps({"id": 7, "result": {"product": "HeadlessChrome"}}).encode() + b"\0"
    fake.write(raw[:5])
    fake.write(raw[5:])

    assert fake.transport.receive(1.0) == {"id": 7, "result": {"product": "HeadlessChrome"}}


def test_receive_splits_several_messages_in_one_read(fake: FakeBrowser) -> None:
    fake.write(b'{"id":1,"result":{}}\0{"method":"Page.loadEventFired","params":{}}\0')

    assert fake.transport.receive(1.0) == {"id": 1, "result": {}}
    assert fake.transport.receive(1.0) == {"method": "Page.loadEventFired", "params": {}}


def test_receive_times_out_with_none(fake: FakeBrowser) -> None:
    start = time.monotonic()

    assert fake.transport.receive(0.1) is None
    assert time.monotonic() - start < 1.0


def test_closed_pipe_is_unavailable(fake: FakeBrowser) -> None:
    os.close(fake.resp_w)

    with pytest.raises(ResearchError, match="closed") as caught:
        fake.transport.receive(1.0)
    assert caught.value.code == "upstream_error"


def test_oversized_message_is_rejected(fake: FakeBrowser) -> None:
    def flood() -> None:
        chunk = b"x" * 65536
        try:
            for _ in range(MAX_MESSAGE_BYTES // len(chunk) + 2):
                os.write(fake.resp_w, chunk)
        except OSError:
            pass

    writer = threading.Thread(target=flood, daemon=True)
    writer.start()

    def drain() -> None:
        while True:
            fake.transport.receive(2.0)

    with pytest.raises(ResearchError, match="too large"):
        drain()
    fake.transport.close()
    writer.join(5)


def test_malformed_json_is_upstream_error(fake: FakeBrowser) -> None:
    fake.write(b"{not json\0")

    with pytest.raises(ResearchError, match="unreadable"):
        fake.transport.receive(1.0)


# --- klien: id per perintah, event diantre, tenggat ----------------------------------------


def test_call_returns_matching_result_and_queues_interleaved_events(fake: FakeBrowser) -> None:
    client = CdpClient(fake.transport)
    fake.write(
        b'{"method":"Target.targetCreated","params":{"targetInfo":{}}}\0'
        b'{"id":99,"result":{"stale":true}}\0'
        b'{"id":1,"result":{"targetId":"T1"}}\0'
    )

    result = client.call("Target.createTarget", {"url": "about:blank"}, timeout_s=1.0)

    assert result == {"targetId": "T1"}
    event = client.wait_for("Target.targetCreated", timeout_s=0.1)
    assert event["params"] == {"targetInfo": {}}
    sent = fake.read_commands()
    assert sent == [{"id": 1, "method": "Target.createTarget", "params": {"url": "about:blank"}}]


def test_ids_increase_and_session_id_is_attached(fake: FakeBrowser) -> None:
    client = CdpClient(fake.transport)
    fake.write(b'{"id":1,"result":{}}\0{"id":2,"result":{}}\0')

    client.call("Page.enable", session="S1", timeout_s=1.0)
    client.call("Runtime.enable", session="S1", timeout_s=1.0)

    sent = fake.read_commands()
    assert [m["id"] for m in sent] == [1, 2]
    assert all(m["sessionId"] == "S1" for m in sent)


def test_call_without_reply_times_out(fake: FakeBrowser) -> None:
    client = CdpClient(fake.transport)

    with pytest.raises(ResearchError) as caught:
        client.call("Page.navigate", {"url": "https://x.y/"}, timeout_s=0.2)
    assert caught.value.code == "timeout"


def test_events_trickling_in_do_not_extend_the_deadline(fake: FakeBrowser) -> None:
    client = CdpClient(fake.transport)
    stop = threading.Event()

    def chatter() -> None:
        while not stop.is_set():
            fake.write(b'{"method":"Network.dataReceived","params":{}}\0')
            time.sleep(0.02)

    writer = threading.Thread(target=chatter, daemon=True)
    writer.start()
    start = time.monotonic()
    try:
        with pytest.raises(ResearchError):
            client.call("Page.navigate", timeout_s=0.3)
    finally:
        stop.set()
        writer.join(2)
    assert time.monotonic() - start < 1.5


def test_error_reply_becomes_upstream_error(fake: FakeBrowser) -> None:
    client = CdpClient(fake.transport)
    fake.write(b'{"id":1,"error":{"code":-32000,"message":"Cannot navigate"}}\0')

    with pytest.raises(ResearchError, match="Cannot navigate") as caught:
        client.call("Page.navigate", {"url": "x"}, timeout_s=1.0)
    assert caught.value.code == "upstream_error"


def test_handlers_run_while_waiting_and_their_events_are_not_queued(fake: FakeBrowser) -> None:
    client = CdpClient(fake.transport)
    seen: list[str] = []
    client.on("Fetch.requestPaused", lambda event: seen.append(str(event.get("sessionId"))))
    fake.write(
        b'{"method":"Fetch.requestPaused","sessionId":"S1","params":{"requestId":"a"}}\0'
        b'{"id":1,"result":{"frameId":"F"}}\0'
    )

    client.call("Page.navigate", {"url": "https://x.y/"}, timeout_s=1.0)

    assert seen == ["S1"]
    with pytest.raises(ResearchError):
        client.wait_for("Fetch.requestPaused", timeout_s=0.05)


def test_wait_for_matches_predicate_and_keeps_other_events(fake: FakeBrowser) -> None:
    client = CdpClient(fake.transport)
    fake.write(
        b'{"method":"Page.loadEventFired","sessionId":"OTHER","params":{}}\0'
        b'{"method":"Page.loadEventFired","sessionId":"S1","params":{}}\0'
    )

    event = client.wait_for(
        "Page.loadEventFired", lambda e: e.get("sessionId") == "S1", timeout_s=1.0
    )

    assert event["sessionId"] == "S1"
    other = client.wait_for("Page.loadEventFired", timeout_s=0.1)
    assert other["sessionId"] == "OTHER"


def test_notify_sends_without_waiting(fake: FakeBrowser) -> None:
    client = CdpClient(fake.transport)

    client.notify("Fetch.continueRequest", {"requestId": "a"}, session="S1")

    assert fake.read_commands() == [
        {"id": 1, "method": "Fetch.continueRequest", "params": {"requestId": "a"},
         "sessionId": "S1"}
    ]  # fmt: skip


def test_pump_handles_events_for_a_while_and_reports_activity(fake: FakeBrowser) -> None:
    client = CdpClient(fake.transport)
    seen: list[object] = []
    client.on("Fetch.requestPaused", seen.append)
    fake.write(b'{"method":"Fetch.requestPaused","params":{"requestId":"a"}}\0')

    client.pump(0.1)

    assert len(seen) == 1


# --- fd di atas FD_SETSIZE (review R2 L1) ----------------------------------------------------

HIGH_FD = 2000  # select.select menolak fd >= 1024 (ValueError); proses ber-thread bisa sampai


def high_fd(fd: int) -> int:
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft <= HIGH_FD + 10:
        if hard != resource.RLIM_INFINITY and hard <= HIGH_FD + 10:
            pytest.skip("fd limit too low for a high fd")
        resource.setrlimit(resource.RLIMIT_NOFILE, (HIGH_FD + 64, hard))
    moved = fcntl.fcntl(fd, fcntl.F_DUPFD, HIGH_FD)
    os.close(fd)
    return moved


def test_transport_works_with_file_descriptors_above_fd_setsize() -> None:
    cmd_r, cmd_w = os.pipe()
    resp_r, resp_w = os.pipe()
    high_r, high_w = high_fd(resp_r), high_fd(cmd_w)
    transport = PipeTransport(high_r, high_w)
    try:
        transport.send({"id": 1, "method": "Browser.getVersion"})
        os.write(resp_w, b'{"id":1,"result":{}}\0')

        assert transport.receive(2.0) == {"id": 1, "result": {}}
        assert os.read(cmd_r, 4096).endswith(b"\0")
    finally:
        transport.close()
        for fd in (cmd_r, resp_w):
            os.close(fd)


def test_send_on_a_closed_transport_is_upstream_error(fake: FakeBrowser) -> None:
    fake.transport.close()

    with pytest.raises(ResearchError) as caught:
        fake.transport.send({"id": 1, "method": "Browser.getVersion"})
    assert caught.value.code == "upstream_error"
