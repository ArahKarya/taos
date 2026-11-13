"""Review R2 L6: alamat antarmuka mesin ini dibaca tanpa netlink (/sys, ioctl, /proc)."""

import sys
from pathlib import Path

import pytest

from taos.research.browser.localaddrs import interface_addresses, parse_if_inet6

IF_INET6 = """\
00000000000000000000000000000001 01 80 10 80       lo
20010db8000000000000000000000042 02 40 00 80     eth0
fe80000000000000021122fffe334455 02 40 20 80     eth0
garbage
"""


def test_if_inet6_lines_become_canonical_addresses() -> None:
    assert parse_if_inet6(IF_INET6) == {"::1", "2001:db8::42", "fe80::211:22ff:fe33:4455"}


def test_unreadable_sources_give_an_empty_set(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing")

    assert interface_addresses(missing, missing) == frozenset()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /sys and /proc only")
def test_linux_lists_the_loopback_interface() -> None:
    assert "127.0.0.1" in interface_addresses()
