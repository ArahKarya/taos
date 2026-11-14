from collections.abc import Iterator
from pathlib import Path

import pytest

from taos.obs import activity
from taos.obs import logging as obs_logging
from tests import network_guard


@pytest.fixture(autouse=True)
def _isolated_taos_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Aturan proyek: test tidak pernah menulis ke ~/.taos."""
    home = tmp_path_factory.mktemp("taos-home")
    monkeypatch.setenv("TAOS_HOME", str(home))
    return home


@pytest.fixture(autouse=True)
def _clean_secret_registry() -> Iterator[None]:
    obs_logging.clear_registered_secrets()
    yield
    obs_logging.clear_registered_secrets()


@pytest.fixture(autouse=True)
def _fresh_activity() -> Iterator[activity.Recorder]:
    """Cincin aktivitas per proses: tiap test mendapat perekam kosong sendiri."""
    mine = activity.Recorder()
    previous = activity.install(mine)
    yield mine
    activity.install(previous)


@pytest.fixture
def activity_ring(_fresh_activity: activity.Recorder) -> activity.Recorder:
    return _fresh_activity


@pytest.fixture
def taos_home(_isolated_taos_home: Path) -> Path:
    return _isolated_taos_home


@pytest.fixture(autouse=True)
def _no_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Aturan proyek: test tidak memanggil jaringan sungguhan (kecuali bertanda `network`)."""
    if request.node.get_closest_marker("network") is not None:
        yield
        return
    with network_guard.guard(monkeypatch) as attempts:
        yield
    assert attempts == [], f"test tried to reach the network: {attempts}"
