"""Penjaga jaringan untuk test: hanya loopback dan socket Unix yang boleh.

Kriteria penerimaan F1/F3/F4 menuntut tidak ada test yang memanggil jaringan sungguhan (Binance,
Telegram, 9router, RPC publik). Penjaga ini membuatnya bisa dibuktikan: setiap `connect` atau
resolusi DNS ke host non-loopback dicatat dan menggagalkan test, walaupun kode yang diuji menelan
`OSError`-nya. Test bertanda `network` (dilewati secara default) dikecualikan.
"""

import ipaddress
import socket
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

_LOCAL_NAMES = frozenset({"localhost", "localhost.", ""})


class NetworkAccessError(OSError):
    """Test mencoba keluar dari mesin."""


def _is_local_host(host: object) -> bool:
    if host is None:
        return True
    text = host.decode() if isinstance(host, bytes) else str(host)
    if text.lower() in _LOCAL_NAMES or text.lower().endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(text.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _is_local_address(family: int, address: object) -> bool:
    if family == getattr(socket, "AF_UNIX", None):
        return True
    if isinstance(address, tuple) and address:
        return _is_local_host(address[0])  # pyright: ignore[reportUnknownArgumentType]
    return False


@contextmanager
def guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Memasang penjaga; daftar yang dikembalikan berisi host yang dicoba."""
    attempts: list[str] = []
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def checked(real: Callable[..., Any]) -> Callable[..., Any]:
        def connect(self: socket.socket, address: Any) -> Any:
            if not _is_local_address(self.family, address):
                attempts.append(repr(address))
                raise NetworkAccessError(f"network access blocked in tests: {address!r}")
            return real(self, address)

        return connect

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if not _is_local_host(host):
            attempts.append(str(host))
            raise socket.gaierror(socket.EAI_NONAME, f"DNS blocked in tests: {host}")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", checked(real_connect))
    monkeypatch.setattr(socket.socket, "connect_ex", checked(real_connect_ex))
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    yield attempts
