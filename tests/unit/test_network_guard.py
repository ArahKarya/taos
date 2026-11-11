"""Penjaga jaringan test (tests/network_guard.py) benar-benar memblokir dan mencatat."""

import socket

import httpx
import pytest

from tests import network_guard


def test_dns_and_connect_to_remote_hosts_are_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    with network_guard.guard(monkeypatch) as attempts:
        with pytest.raises(socket.gaierror):
            socket.getaddrinfo("api.binance.com", 443)
        with (
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
            pytest.raises(network_guard.NetworkAccessError),
        ):
            sock.connect(("203.0.113.7", 443))
        with pytest.raises(httpx.ConnectError):
            httpx.get("https://api.telegram.org/", timeout=1)

    assert attempts[:2] == ["api.binance.com", "('203.0.113.7', 443)"]
    assert "api.telegram.org" in attempts


def test_loopback_and_unix_sockets_are_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    with network_guard.guard(monkeypatch) as attempts:
        socket.getaddrinfo("localhost", 80)
        socket.getaddrinfo("127.0.0.1", 80)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            with socket.create_connection(server.getsockname(), timeout=1):
                pass

    assert attempts == []
