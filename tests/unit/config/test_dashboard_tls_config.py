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


def test_auth_defaults_to_token() -> None:
    assert DashboardConfig().auth == "token"
    assert DashboardConfig().allowed_peers == ()


def test_tailnet_mode_with_tailscale_peers() -> None:
    config = DashboardConfig(auth="tailnet", allowed_peers=("100.101.102.103", "fd7a:115c:a1e0::5"))

    assert config.auth == "tailnet"


@pytest.mark.parametrize(
    "peer", ["192.168.1.2", "8.8.8.8", "127.0.0.1", "not-an-ip", "100.64.0.0/10"]
)
def test_allowed_peers_must_be_single_tailscale_addresses(peer: str) -> None:
    with pytest.raises(ValidationError, match="allowed_peers"):
        DashboardConfig(auth="tailnet", allowed_peers=(peer,))


def test_unknown_auth_mode_is_refused() -> None:
    with pytest.raises(ValidationError):
        DashboardConfig(auth="none")  # pyright: ignore[reportArgumentType]
