"""Daftar antarmuka IPv4 (Linux): dipakai pemeriksaan bind mode tailnet (B58 review)."""

import sys

import pytest

from taos.dashboard import netif
from taos.dashboard.netif import list_ipv4_interfaces


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="ioctl SIOCGIFADDR hanya Linux")
def test_linux_lists_loopback() -> None:
    found = list_ipv4_interfaces()

    assert found is not None
    assert "127.0.0.1" in found.values()


@pytest.mark.skipif(sys.platform.startswith("linux"), reason="perilaku platform non-Linux")
def test_other_platforms_report_unsupported() -> None:
    assert list_ipv4_interfaces() is None


def test_linux_listing_does_not_need_netlink(monkeypatch: pytest.MonkeyPatch) -> None:
    # Unit systemd dashboard memakai RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6:
    # socket.if_nameindex() (netlink) gagal EAFNOSUPPORT di sana. Nama antarmuka harus dibaca
    # tanpa netlink.
    def no_netlink() -> list[tuple[int, str]]:
        raise OSError(97, "Address family not supported by protocol")

    def fake_ioctl(_fd: int, _request: int, arg: bytes) -> bytes:
        name = arg.split(b"\0", 1)[0]
        if name == b"tailscale0":
            return b"\0" * 20 + bytes([100, 101, 203, 54]) + b"\0" * 232
        raise OSError(99, "Cannot assign requested address")

    monkeypatch.setattr(netif.sys, "platform", "linux")
    monkeypatch.setattr(netif.socket, "if_nameindex", no_netlink)
    monkeypatch.setattr(netif.os, "listdir", lambda _path: ["lo", "tailscale0", "eth0"])
    monkeypatch.setattr(netif.fcntl, "ioctl", fake_ioctl)

    assert netif.list_ipv4_interfaces() == {"tailscale0": "100.101.203.54"}
    assert netif.check_tailscale_bind("100.101.203.54") is None


def test_linux_listing_failure_is_a_clear_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_path: str) -> list[str]:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(netif.sys, "platform", "linux")
    monkeypatch.setattr(netif.os, "listdir", broken)

    with pytest.raises(netif.InterfaceError, match="cannot list network interfaces"):
        netif.check_tailscale_bind("100.101.203.54")
