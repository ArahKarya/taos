from collections.abc import Iterator
from pathlib import Path

import pytest

from taos.obs import logging as obs_logging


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


@pytest.fixture
def taos_home(_isolated_taos_home: Path) -> Path:
    return _isolated_taos_home
