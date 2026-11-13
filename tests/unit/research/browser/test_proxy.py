"""Proxy egress per sesi browser: resolusi sendiri, alamat diperiksa, koneksi ke IP yang dicek.

Upstream palsu: `connector` dicatat dan dihubungkan ke socketpair, jadi tidak ada jaringan
sungguhan dan alamat tujuan yang dipakai proxy bisa dibuktikan.
"""

import contextlib
import socket
import threading
import time
from collections.abc import Iterable, Iterator

import pytest

from taos.research.browser.hosts import AddressGuard
from taos.research.browser.proxy import EgressProxy
from tests.unit.research.browser.test_cdp import high_fd

TABLE = {
    "public.example.net": ["93.184.216.34"],
    "private.example.net": ["10.1.2.3"],
    "metadata.example.net": ["169.254.169.254"],
}


def _resolver(host: str) -> Iterable[str]:
    if host not in TABLE:
        raise OSError("no such host")
    return TABLE[host]


class Upstream:
    """Pengganti `socket.create_connection`: echo untuk tunnel, jawaban tetap untuk HTTP."""

    def __init__(self, mode: str = "echo") -> None:
        self.mode = mode
        self.calls: list[tuple[str, int]] = []
        self.received: list[bytes] = []

    def connect(self, address: str, port: int, timeout_s: float) -> socket.socket:
        del timeout_s
        self.calls.append((address, port))
        ours, theirs = socket.socketpair()
        threading.Thread(target=self._serve, args=(theirs,), daemon=True).start()
        return ours

    def _serve(self, sock: socket.socket) -> None:
        with sock:
            sock.settimeout(5)
            if self.mode == "http":
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = sock.recv(4096)
                    if not chunk:
                        return
                    data += chunk
                self.received.append(data)
                sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                return
            while chunk := sock.recv(4096):
                sock.sendall(chunk)


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


def _proxy(upstream: Upstream, **kwargs: object) -> EgressProxy:
    guard = kwargs.pop("guard", None) or AddressGuard(_resolver)
    proxy = EgressProxy(guard, connector=upstream.connect, **kwargs)  # type: ignore[arg-type]
    proxy.start()
    return proxy


@pytest.fixture
def running(upstream: Upstream) -> Iterator[EgressProxy]:
    proxy = _proxy(upstream)
    yield proxy
    proxy.close()


def _ask(proxy: EgressProxy, request: bytes) -> tuple[socket.socket, bytes]:
    client = socket.create_connection(("127.0.0.1", proxy.port), timeout=5)
    client.sendall(request)
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = client.recv(4096)
        if not chunk:
            break
        head += chunk
    return client, head


def _status(head: bytes) -> int:
    return int(head.split(b" ", 2)[1]) if head else 0


# --- CONNECT ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    ["10.0.0.1:443", "127.0.0.1:443", "[::1]:443", "169.254.169.254:80", "100.64.0.1:443",
     "[fd00::1]:443", "private.example.net:443", "metadata.example.net:80", "localhost:443"],
)  # fmt: skip
def test_connect_to_private_targets_is_refused_without_connecting(
    running: EgressProxy, upstream: Upstream, target: str
) -> None:
    client, head = _ask(running, f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    client.close()

    assert _status(head) == 403
    assert upstream.calls == []
    assert running.refused


def test_connect_to_public_host_tunnels_to_the_vetted_address(
    running: EgressProxy, upstream: Upstream
) -> None:
    client, head = _ask(running, b"CONNECT public.example.net:443 HTTP/1.1\r\n\r\n")
    client.sendall(b"tls-bytes")
    echoed = client.recv(64)
    client.close()

    assert _status(head) == 200
    assert echoed == b"tls-bytes"
    assert upstream.calls == [("93.184.216.34", 443)]


@pytest.mark.parametrize("port", [22, 8080, 8443, 9222])
def test_non_standard_ports_are_refused(
    running: EgressProxy, upstream: Upstream, port: int
) -> None:
    client, head = _ask(running, f"CONNECT public.example.net:{port} HTTP/1.1\r\n\r\n".encode())
    client.close()

    assert _status(head) == 403
    assert upstream.calls == []


def test_rebinding_resolver_is_never_asked_twice(upstream: Upstream) -> None:
    answers = iter([["93.184.216.34"], ["10.0.0.1"], ["127.0.0.1"]])
    asked: list[str] = []

    def rebinding(host: str) -> Iterable[str]:
        asked.append(host)
        return next(answers)

    proxy = _proxy(upstream, guard=AddressGuard(rebinding))
    try:
        for _ in range(3):
            client, head = _ask(proxy, b"CONNECT rebind.example.net:443 HTTP/1.1\r\n\r\n")
            client.close()
            assert _status(head) == 200
    finally:
        proxy.close()

    assert asked == ["rebind.example.net"]
    assert upstream.calls == [("93.184.216.34", 443)] * 3


def test_slow_dns_is_refused_in_time_and_does_not_serialize_other_hosts(
    upstream: Upstream,
) -> None:
    # Review R2 M1: resolusi lambat tidak menahan thread proxy lain (tanpa kunci global).
    def resolve(host: str) -> Iterable[str]:
        if host == "slow.example.net":
            time.sleep(5)
        return ["93.184.216.34"]

    proxy = _proxy(upstream, guard=AddressGuard(resolve, resolve_timeout_s=1.5))
    slow: list[bytes] = []

    def ask_slow() -> None:
        slow_client, slow_head = _ask(proxy, b"CONNECT slow.example.net:443 HTTP/1.1\r\n\r\n")
        slow_client.close()
        slow.append(slow_head)

    try:
        waiter = threading.Thread(target=ask_slow)
        start = time.monotonic()
        waiter.start()
        time.sleep(0.1)
        client, head = _ask(proxy, b"CONNECT fast.example.net:443 HTTP/1.1\r\n\r\n")
        fast_s = time.monotonic() - start
        client.close()
        waiter.join(5)
        slow_s = time.monotonic() - start
    finally:
        proxy.close()

    assert _status(head) == 200
    assert fast_s < 1.0
    assert _status(slow[0]) == 403
    assert slow_s < 3.0


# --- HTTP polos (absolute-form) dan upgrade WebSocket --------------------------------------


def test_plain_http_absolute_form_is_rewritten_to_origin_form() -> None:
    upstream = Upstream("http")
    proxy = _proxy(upstream)
    try:
        client, head = _ask(
            proxy,
            b"GET http://public.example.net/news?page=2 HTTP/1.1\r\nHost: public.example.net\r\n"
            b"Proxy-Connection: keep-alive\r\nProxy-Authorization: Basic eA==\r\n\r\n",
        )
        client.close()
    finally:
        proxy.close()

    assert _status(head) == 200
    assert upstream.calls == [("93.184.216.34", 80)]
    sent = upstream.received[0].decode()
    assert sent.startswith("GET /news?page=2 HTTP/1.1\r\n")
    assert "Host: public.example.net" in sent
    assert "proxy-" not in sent.lower()
    assert "Connection: close" in sent


def test_plain_http_host_header_comes_from_the_target_not_the_client() -> None:
    # Review R2 L2: Host dari klien bisa menunjuk vhost lain di IP yang sama.
    upstream = Upstream("http")
    proxy = _proxy(upstream)
    try:
        client, head = _ask(
            proxy,
            b"GET http://public.example.net/x HTTP/1.1\r\nHost: admin.internal\r\n"
            b"hOsT: other.example\r\nAccept: */*\r\n\r\n",
        )
        client.close()
    finally:
        proxy.close()

    assert _status(head) == 200
    sent = upstream.received[0].decode()
    hosts = [line for line in sent.split("\r\n") if line.lower().startswith("host:")]
    assert hosts == ["Host: public.example.net"]
    assert "Accept: */*" in sent


def test_plain_http_pipelined_requests_are_refused() -> None:
    upstream = Upstream("http")
    proxy = _proxy(upstream)
    try:
        client, head = _ask(
            proxy,
            b"GET http://public.example.net/a HTTP/1.1\r\n\r\n"
            b"POST /b HTTP/1.1\r\nHost: public.example.net\r\nContent-Length: 4\r\n\r\nleak",
        )
        client.close()
    finally:
        proxy.close()

    assert _status(head) == 400
    assert upstream.calls == []


@pytest.mark.parametrize(
    "extra", [b"Content-Length: 4\r\n", b"Transfer-Encoding: chunked\r\n"]
)  # fmt: skip
def test_plain_http_requests_with_a_body_are_refused(
    running: EgressProxy, upstream: Upstream, extra: bytes
) -> None:
    client, head = _ask(running, b"GET http://public.example.net/a HTTP/1.1\r\n" + extra + b"\r\n")
    client.close()

    assert _status(head) == 400
    assert upstream.calls == []


class KeepAlive(Upstream):
    """Upstream yang mau melayani banyak request di satu koneksi (mengabaikan Connection)."""

    def _serve(self, sock: socket.socket) -> None:
        with sock:
            sock.settimeout(3)
            data = b""
            try:
                while chunk := sock.recv(4096):
                    data += chunk
                    while b"\r\n\r\n" in data:
                        request, _sep, data = data.partition(b"\r\n\r\n")
                        self.received.append(request)
                        sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            except OSError:
                return


def test_plain_http_second_request_on_the_connection_never_reaches_upstream() -> None:
    upstream = KeepAlive()
    proxy = _proxy(upstream)
    try:
        client, head = _ask(proxy, b"GET http://public.example.net/a HTTP/1.1\r\n\r\n")
        client.sendall(b"POST /b HTTP/1.1\r\nHost: public.example.net\r\n\r\n")
        client.settimeout(3)
        rest = b""
        with contextlib.suppress(OSError):
            while chunk := client.recv(4096):
                rest += chunk
        client.close()
    finally:
        proxy.close()

    assert _status(head) == 200
    assert len(upstream.received) == 1
    assert b"POST" not in b"".join(upstream.received)


def test_websocket_upgrade_refused_by_upstream_does_not_open_a_two_way_pipe() -> None:
    upstream = KeepAlive()  # menjawab 200, bukan 101
    proxy = _proxy(upstream)
    try:
        client, head = _ask(
            proxy,
            b"GET http://public.example.net/ws HTTP/1.1\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\n\r\n",
        )
        client.sendall(b"POST /b HTTP/1.1\r\nHost: public.example.net\r\n\r\n")
        client.settimeout(3)
        with contextlib.suppress(OSError):
            while client.recv(4096):
                pass
        client.close()
    finally:
        proxy.close()

    assert _status(head) == 200
    assert len(upstream.received) == 1


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def test_plain_http_non_read_methods_are_refused(
    running: EgressProxy, upstream: Upstream, method: str
) -> None:
    request = f"{method} http://public.example.net/x HTTP/1.1\r\nContent-Length: 0\r\n\r\n"
    client, head = _ask(running, request.encode())
    client.close()

    assert _status(head) == 403
    assert upstream.calls == []


def test_plain_http_to_private_address_is_refused(running: EgressProxy, upstream: Upstream) -> None:
    client, head = _ask(running, b"GET http://192.168.1.1/admin HTTP/1.1\r\n\r\n")
    client.close()

    assert _status(head) == 403
    assert upstream.calls == []


def test_websocket_upgrade_to_private_address_is_refused(
    running: EgressProxy, upstream: Upstream
) -> None:
    client, head = _ask(
        running,
        b"GET http://127.0.0.1:9000/ws HTTP/1.1\r\nHost: 127.0.0.1:9000\r\nUpgrade: websocket\r\n"
        b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n\r\n",
    )
    client.close()

    assert _status(head) == 403
    assert upstream.calls == []


def test_websocket_upgrade_to_public_host_keeps_the_upgrade_headers() -> None:
    upstream = Upstream("http")
    proxy = _proxy(upstream)
    try:
        client, _head = _ask(
            proxy,
            b"GET http://public.example.net/ws HTTP/1.1\r\nHost: public.example.net\r\n"
            b"Upgrade: websocket\r\nConnection: Upgrade\r\n\r\n",
        )
        client.close()
    finally:
        proxy.close()

    sent = upstream.received[0].decode()
    assert "Upgrade: websocket" in sent
    assert "Connection: Upgrade" in sent


@pytest.mark.parametrize(
    "request_line",
    [b"GET / HTTP/1.1", b"GET ftp://public.example.net/ HTTP/1.1", b"garbage",
     b"GET https://public.example.net/ HTTP/1.1"],
)  # fmt: skip
def test_malformed_or_non_proxy_requests_are_rejected(
    running: EgressProxy, upstream: Upstream, request_line: bytes
) -> None:
    client, head = _ask(running, request_line + b"\r\nHost: x\r\n\r\n")
    client.close()

    assert _status(head) in {400, 403}
    assert upstream.calls == []


# --- batas -------------------------------------------------------------------------------


def test_oversized_request_head_is_rejected(running: EgressProxy, upstream: Upstream) -> None:
    filler = b"X-Pad: " + b"a" * 70_000 + b"\r\n"
    client, head = _ask(running, b"GET http://public.example.net/ HTTP/1.1\r\n" + filler + b"\r\n")
    client.close()

    assert _status(head) in {400, 431}
    assert upstream.calls == []


def test_connection_limit_answers_503(upstream: Upstream) -> None:
    proxy = _proxy(upstream, max_connections=1)
    try:
        first, head1 = _ask(proxy, b"CONNECT public.example.net:443 HTTP/1.1\r\n\r\n")
        second, head2 = _ask(proxy, b"CONNECT public.example.net:443 HTTP/1.1\r\n\r\n")
        first.close()
        second.close()
    finally:
        proxy.close()

    assert _status(head1) == 200
    assert _status(head2) == 503


def test_session_byte_budget_closes_the_tunnel(upstream: Upstream) -> None:
    proxy = _proxy(upstream, max_bytes=1000)
    try:
        client, _head = _ask(proxy, b"CONNECT public.example.net:443 HTTP/1.1\r\n\r\n")
        total = 0
        client.settimeout(3)
        try:
            for _ in range(20):
                client.sendall(b"x" * 400)
                chunk = client.recv(4096)
                if not chunk:
                    break
                total += len(chunk)
        except OSError:
            pass
        client.close()
    finally:
        proxy.close()

    assert total <= 1000


def test_close_ends_open_tunnels_and_stops_listening(upstream: Upstream) -> None:
    proxy = _proxy(upstream)
    client, _head = _ask(proxy, b"CONNECT public.example.net:443 HTTP/1.1\r\n\r\n")
    port = proxy.port

    proxy.close()

    client.settimeout(3)
    assert client.recv(10) == b""
    client.close()
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", port), timeout=1).close()


def test_idle_tunnel_times_out(upstream: Upstream) -> None:
    proxy = _proxy(upstream, idle_timeout_s=0.3)
    try:
        client, _head = _ask(proxy, b"CONNECT public.example.net:443 HTTP/1.1\r\n\r\n")
        client.settimeout(3)
        start = time.monotonic()
        assert client.recv(10) == b""
        assert time.monotonic() - start < 2.5
        client.close()
    finally:
        proxy.close()


def test_tunnel_relays_with_file_descriptors_above_fd_setsize() -> None:
    # Review R2 L1: select.select menolak fd >= 1024; proxy memakai selectors.
    proxy = EgressProxy(AddressGuard(_resolver), idle_timeout_s=2.0)
    client_end, proxy_client = socket.socketpair()
    proxy_upstream, upstream_end = socket.socketpair()
    high = [socket.socket(fileno=high_fd(s.detach())) for s in (proxy_client, proxy_upstream)]
    relay = threading.Thread(target=proxy._relay, args=(high[0], high[1]), daemon=True)  # pyright: ignore[reportPrivateUsage]
    relay.start()
    try:
        client_end.sendall(b"ping")
        upstream_end.settimeout(3)
        assert upstream_end.recv(16) == b"ping"
        upstream_end.sendall(b"pong")
        client_end.settimeout(3)
        assert client_end.recv(16) == b"pong"
    finally:
        upstream_end.close()
        relay.join(3)
        for sock in (*high, client_end):
            sock.close()

    assert not relay.is_alive()


def test_proxy_listens_on_loopback_only(running: EgressProxy) -> None:
    assert running.address == "127.0.0.1"
    assert running.port > 0
