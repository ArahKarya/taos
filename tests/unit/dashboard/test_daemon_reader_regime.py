"""M2: bacaan `regime` yang lambat tidak boleh meracuni backoff/lock market, candles, activity."""

import threading
from pathlib import Path
from typing import Any

import pytest

from taos.config.profile import ProfilePaths
from taos.dashboard import daemon as daemon_mod
from taos.dashboard.daemon import REGIME_TIMEOUT_S, DaemonReader, DaemonReadError
from taos.rpc.client import DaemonUnavailableError


@pytest.fixture(autouse=True)
def _owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daemon_mod, "daemon_owner", lambda _paths: 0)


def _paths() -> ProfilePaths:
    return ProfilePaths(name="demo", root=Path("/nonexistent"))


def test_regime_has_its_own_timeout_above_the_daemon_deadline() -> None:
    seen: dict[str, float] = {}

    def caller(_sock: object, method: str, _params: object, *, timeout_s: float, **_k: Any) -> Any:
        seen[method] = timeout_s
        return {}

    reader = DaemonReader(caller=caller)
    reader.read(_paths(), "market")
    reader.read(_paths(), "regime", {"timeframe": "1h"})
    assert seen["market"] == reader.timeout_s
    assert seen["regime"] == REGIME_TIMEOUT_S
    assert REGIME_TIMEOUT_S > 6.0  # di atas tenggat total daemon (RegimeService.DEADLINE_S)


def test_a_failed_regime_read_does_not_back_off_market_candles_or_activity() -> None:
    def caller(_sock: object, method: str, _params: object, **_k: Any) -> Any:
        if method == "regime":
            raise DaemonUnavailableError("timed out")
        return {"ok": method}

    reader = DaemonReader(caller=caller)
    with pytest.raises(DaemonReadError):
        reader.read(_paths(), "regime", {"timeframe": "1h"})
    for method in ("market", "candles", "activity"):
        assert reader.read(_paths(), method, {"limit": 1}) == {"ok": method}
    with pytest.raises(DaemonReadError, match="not retried"):  # regime sendiri tetap di-backoff
        reader.read(_paths(), "regime", {"timeframe": "1h"})


def test_a_failed_core_read_does_not_back_off_regime() -> None:
    def caller(_sock: object, method: str, _params: object, **_k: Any) -> Any:
        if method == "market":
            raise DaemonUnavailableError("timed out")
        return {"ok": method}

    reader = DaemonReader(caller=caller)
    with pytest.raises(DaemonReadError):
        reader.read(_paths(), "market")
    assert reader.read(_paths(), "regime", {"timeframe": "1h"}) == {"ok": "regime"}


def test_a_slow_regime_read_does_not_hold_the_lock_of_the_live_reads() -> None:
    entered, release = threading.Event(), threading.Event()

    def caller(_sock: object, method: str, _params: object, **_k: Any) -> Any:
        if method == "regime":
            entered.set()
            release.wait(10)
        return {"ok": method}

    reader = DaemonReader(caller=caller)
    slow = threading.Thread(target=lambda: reader.read(_paths(), "regime", {"timeframe": "1h"}))
    slow.start()
    assert entered.wait(5)
    done: list[Any] = []
    fast = threading.Thread(target=lambda: done.append(reader.read(_paths(), "activity")))
    fast.start()
    fast.join(2)
    try:
        assert done == [{"ok": "activity"}]  # tidak menunggu regime yang sedang berjalan
    finally:
        release.set()
        slow.join(5)
