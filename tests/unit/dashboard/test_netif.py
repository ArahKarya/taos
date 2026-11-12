"""Daftar antarmuka IPv4 (Linux): dipakai pemeriksaan bind mode tailnet (B58 review)."""

import sys

import pytest

from taos.dashboard.netif import list_ipv4_interfaces


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="ioctl SIOCGIFADDR hanya Linux")
def test_linux_lists_loopback() -> None:
    found = list_ipv4_interfaces()

    assert found is not None
    assert "127.0.0.1" in found.values()


@pytest.mark.skipif(sys.platform.startswith("linux"), reason="perilaku platform non-Linux")
def test_other_platforms_report_unsupported() -> None:
    assert list_ipv4_interfaces() is None
