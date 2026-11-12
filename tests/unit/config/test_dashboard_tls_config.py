"""`dashboard.tls_cert` / `tls_key` (B58): keduanya atau tidak sama sekali, path absolut."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from taos.config.schema import DashboardConfig


def test_tls_is_off_by_default() -> None:
    config = DashboardConfig()

    assert config.tls_cert is None
    assert config.tls_key is None


def test_both_absolute_paths_are_accepted() -> None:
    config = DashboardConfig(
        tls_cert=Path("/etc/taos/dash.crt"), tls_key=Path("/etc/taos/dash.key")
    )

    assert config.tls_cert == Path("/etc/taos/dash.crt")


def test_only_one_of_the_pair_is_refused() -> None:
    with pytest.raises(ValidationError, match="both"):
        DashboardConfig(tls_cert=Path("/etc/taos/dash.crt"))
    with pytest.raises(ValidationError, match="both"):
        DashboardConfig(tls_key=Path("/etc/taos/dash.key"))


def test_relative_paths_are_refused() -> None:
    with pytest.raises(ValidationError, match="absolute"):
        DashboardConfig(tls_cert=Path("dash.crt"), tls_key=Path("/etc/taos/dash.key"))
