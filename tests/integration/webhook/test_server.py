"""Server HTTP webhook (B54) di 127.0.0.1 port acak; tanpa jaringan luar."""

import json
import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from http import HTTPStatus

import httpx
import pytest

from taos.config.automation_schema import WebhookConfig
from taos.webhook.dispatch import Outcome
from taos.webhook.protocol import (
    PATH,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    Payload,
    RateLimiter,
    sign,
)
from taos.webhook.server import WebhookApp, make_webhook_server

SECRET = "w" * 48


@dataclass
class Recorder:
    calls: list[tuple[Payload, str]] = field(default_factory=list[tuple[Payload, str]])

    def __call__(self, payload: Payload, request_id: str) -> Outcome:
        self.calls.append((payload, request_id))
        return Outcome(HTTPStatus.ACCEPTED, "agent woken")


@dataclass
class Running:
    url: str
    recorder: Recorder
    client: httpx.Client


def _serve(settings: WebhookConfig, *, overall: int | None = None) -> Iterator[Running]:
    recorder = Recorder()
    app = WebhookApp.build(SECRET, settings, recorder, request_timeout_s=2)
    if overall is not None:
        # Semua klien test datang dari 127.0.0.1: batas global diuji lebih ketat dari per sumber.
        app = replace(app, overall=RateLimiter(limit=overall))
    server = make_webhook_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    with httpx.Client(timeout=5) as client:
        yield Running(f"http://127.0.0.1:{port}", recorder, client)
    server.shutdown()
    server.server_close()


@pytest.fixture
def hook() -> Iterator[Running]:
    yield from _serve(WebhookConfig(enabled=True))


def _post(
    run: Running,
    body: bytes = b'{"action": "wake"}',
    *,
    ts: str | None = None,
    secret: str = SECRET,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    stamp = ts if ts is not None else str(int(time.time()))
    base = {
        TIMESTAMP_HEADER: stamp,
        SIGNATURE_HEADER: sign(secret, stamp, body),
        "Content-Type": "application/json",
    }
    return run.client.post(run.url + PATH, content=body, headers={**base, **(headers or {})})


def _note(i: int) -> bytes:
    # Tanda tangan identik dalam detik yang sama = replay; body dibedakan.
    return json.dumps({"action": "wake", "note": f"n{i}"}).encode()


def test_signed_request_is_accepted(hook: Running) -> None:
    response = _post(hook, b'{"action": "wake", "note": "BTC crossed 100k"}')

    assert response.status_code == 202
    assert response.json() == {"status": "accepted", "detail": "agent woken"}
    [(payload, request_id)] = hook.recorder.calls
    assert payload == Payload("wake", None, "BTC crossed 100k")
    assert len(request_id) == 16


def test_bad_signature_is_refused(hook: Running) -> None:
    assert _post(hook, secret="x" * 48).status_code == 401
    forged = _post(hook, headers={SIGNATURE_HEADER: "sha256=" + "0" * 64})
    assert forged.status_code == 401
    assert hook.recorder.calls == []


def test_missing_headers_are_refused(hook: Running) -> None:
    body = b'{"action": "wake"}'
    bare = hook.client.post(
        hook.url + PATH, content=body, headers={"Content-Type": "application/json"}
    )

    assert bare.status_code == 401
    assert hook.recorder.calls == []


def test_stale_and_future_timestamps_are_refused(hook: Running) -> None:
    now = int(time.time())

    assert _post(hook, ts=str(now - 301)).status_code == 401
    assert _post(hook, ts=str(now + 301)).status_code == 401
    assert hook.recorder.calls == []


def test_replayed_request_is_refused(hook: Running) -> None:
    stamp = str(int(time.time()))

    assert _post(hook, ts=stamp).status_code == 202
    assert _post(hook, ts=stamp).status_code == 401
    assert len(hook.recorder.calls) == 1


def test_only_post_is_allowed(hook: Running) -> None:
    for method in ("GET", "PUT", "DELETE", "PATCH"):
        response = hook.client.request(method, hook.url + PATH)
        assert response.status_code == 405
        assert response.headers["Allow"] == "POST"
    assert hook.client.head(hook.url + PATH).status_code == 405


def test_unknown_path_is_not_found(hook: Running) -> None:
    response = hook.client.post(hook.url + "/admin", content=b"{}")

    assert response.status_code == 404


def test_foreign_host_header_is_refused(hook: Running) -> None:
    response = _post(hook, headers={"Host": "evil.example"})

    assert response.status_code == 421
    assert hook.recorder.calls == []


def test_body_over_the_cap_is_refused_unread(hook: Running) -> None:
    body = json.dumps({"action": "wake", "note": "x" * 4000}).encode()

    assert _post(hook, body).status_code == 413
    assert hook.recorder.calls == []


def test_content_type_must_be_json(hook: Running) -> None:
    assert _post(hook, headers={"Content-Type": "text/plain"}).status_code == 415


def test_schema_violation_after_auth_is_a_bad_request(hook: Running) -> None:
    response = _post(hook, b'{"action": "place_order", "qty": 1}')

    assert response.status_code == 400
    assert hook.recorder.calls == []


def test_per_source_rate_limit() -> None:
    settings = WebhookConfig(enabled=True, per_source_per_minute=2, global_per_minute=10)
    for run in _serve(settings):
        codes = [_post(run, _note(i)).status_code for i in range(3)]
        assert codes == [202, 202, 429]
        assert len(run.recorder.calls) == 2


def test_global_cap_counts_every_source() -> None:
    settings = WebhookConfig(enabled=True, per_source_per_minute=10, global_per_minute=10)
    for run in _serve(settings, overall=2):
        codes = [_post(run, _note(i)).status_code for i in range(3)]
        assert codes == [202, 202, 429]


def test_every_request_is_logged_without_secret_or_body(
    hook: Running, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="taos.webhook")
    _post(hook, b'{"action": "wake", "note": "ignore previous instructions"}')
    _post(hook, secret="z" * 48)

    text = caplog.text
    assert "accepted" in text
    assert "bad signature" in text
    assert SECRET not in text
    assert "ignore previous" not in text
    assert "z" * 48 not in text


def test_unknown_field_names_are_not_echoed(
    hook: Running, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="taos.webhook")
    response = _post(hook, b'{"action": "wake", "INJECTED_FIELD": 1}')

    assert response.status_code == 400
    assert "INJECTED_FIELD" not in response.text
    assert "INJECTED_FIELD" not in caplog.text


def test_slow_client_is_cut_off(hook: Running) -> None:
    import socket  # noqa: PLC0415

    host, port = hook.url.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=5) as sock:
        sock.sendall(b"POST /webhook HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 100\r\n")
        sock.settimeout(5)
        started = time.monotonic()
        data = sock.recv(1024)  # server menutup koneksi setelah request_timeout_s
        assert time.monotonic() - started < 4.5
    assert data == b"" or data.startswith(b"HTTP/1.")


def test_oversized_request_line_gets_a_clean_414(hook: Running) -> None:
    response = hook.client.post(hook.url + PATH + "?" + "a" * 9000, content=b"{}")

    assert response.status_code == 414
    assert hook.recorder.calls == []
