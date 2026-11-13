"""Review R2 L3: perakitan sesi selalu menghentikan Chromium, juga bila `on_start` gagal."""

import os
import stat
from pathlib import Path

import pytest

from taos.research.browser.hosts import AddressGuard, UrlPolicy, parse_allowlist
from taos.research.browser.launch import BrowserProcess, browser_slot
from taos.research.browser.proxy import EgressProxy
from taos.research.browser.runner import Limits, chromium_factory


class StartFailedError(Exception):
    pass


def test_failing_on_start_still_stops_the_browser_and_releases_the_slot(tmp_path: Path) -> None:
    binary = tmp_path / "fake-chromium"
    binary.write_text("#!/bin/sh\nexec sleep 300\n")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    seen: list[BrowserProcess] = []

    def on_start(process: BrowserProcess, proxy: EgressProxy) -> None:
        del proxy
        seen.append(process)
        raise StartFailedError

    factory = chromium_factory(None, finder=lambda _p: str(binary), on_start=on_start)
    policy = UrlPolicy(parse_allowlist([]), AddressGuard(own_addresses=frozenset()))

    with pytest.raises(StartFailedError), factory(policy, Limits(5.0, 10.0)):
        pass

    assert seen
    assert seen[0].stopped
    assert not seen[0].profile_dir.exists()
    with pytest.raises(ProcessLookupError):
        os.killpg(seen[0].pid, 0)
    with browser_slot():
        pass
