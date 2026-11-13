"""Merakit satu sesi browser (B65 §0.5): slot tunggal → proses → CDP → driver → bersih-bersih.

Pengawas (watchdog) membunuh grup proses tepat di tenggat sesi walaupun thread pemanggil sedang
menunggu sesuatu; pipe lalu tertutup, pembacaan gagal, dan `finally` menghapus profil.
"""

import contextlib
import os
import signal
import threading
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass

from taos.research.browser.cdp import CdpClient
from taos.research.browser.driver import CdpDriver
from taos.research.browser.hosts import UrlPolicy
from taos.research.browser.launch import BrowserProcess, browser_slot, find_chromium
from taos.research.browser.proxy import EgressProxy
from taos.research.browser.session import Driver
from taos.research.errors import ResearchError

_WATCHDOG_GRACE_S = 0.5


@dataclass(frozen=True)
class Limits:
    action_timeout_s: float
    session_s: float


DriverFactory = Callable[[UrlPolicy, Limits], AbstractContextManager[Driver]]
Finder = Callable[[str | None], str | None]


OnStart = Callable[[BrowserProcess, EgressProxy], None]


def chromium_factory(
    chromium_path: str | None,
    *,
    extra_args: Sequence[str] = (),
    finder: Finder = find_chromium,
    on_start: OnStart | None = None,
) -> DriverFactory:
    @contextlib.contextmanager
    def factory(policy: UrlPolicy, limits: Limits) -> Generator[Driver]:
        binary = finder(chromium_path)
        if binary is None:
            raise ResearchError(
                "setup_required",
                "chromium not found; install it or set research.browser.chromium_path",
            )
        with browser_slot():
            end = time.monotonic() + limits.session_s
            # Proxy egress berbagi penjaga (dan cache DNS) dengan lapisan CDP sesi ini.
            proxy = EgressProxy(policy.guard, idle_timeout_s=limits.action_timeout_s)
            try:
                port = proxy.start()
                process = BrowserProcess.start(binary, extra_args=extra_args, proxy_port=port)
                with _watched(process, limits) as fired:
                    if on_start is not None:  # di dalam `_watched`: gagal pun browser dihentikan
                        on_start(process, proxy)
                    try:
                        yield _ready_driver(process, policy, limits, end)
                    except ResearchError as failure:
                        raise _timed_out(failure, fired) from None
            finally:
                proxy.close()

    return factory


@contextlib.contextmanager
def _watched(process: BrowserProcess, limits: Limits) -> Generator[threading.Event]:
    """Pengawas tenggat sesi; browser selalu dihentikan saat keluar."""
    fired = threading.Event()
    watchdog = threading.Timer(limits.session_s + _WATCHDOG_GRACE_S,
                               _kill_group, (process.pid, fired))  # fmt: skip
    watchdog.daemon = True
    watchdog.start()
    try:
        yield fired
    finally:
        watchdog.cancel()
        process.stop()


def _ready_driver(
    process: BrowserProcess, policy: UrlPolicy, limits: Limits, end: float
) -> CdpDriver:
    driver = CdpDriver(
        CdpClient(process.transport), policy,
        action_timeout_s=limits.action_timeout_s, session_end=end,
    )  # fmt: skip
    driver.setup()
    return driver


def _kill_group(pgid: int, fired: threading.Event) -> None:
    fired.set()
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)


def _timed_out(failure: ResearchError, fired: threading.Event) -> ResearchError:
    if fired.is_set():
        return ResearchError("timeout", "browser session exceeded its time budget")
    return failure
