"""Mode tailnet: alamat bind 100.64/10 wajib milik antarmuka `tailscale*` (B58 review)."""

import pytest

from taos.dashboard.command import DashboardError, DashboardOptions, prepare
from tests.integration.dashboard.seed import make_profile

TS_BIND = "equity_allocation: 1000\ndashboard:\n  auth: tailnet\n  bind: 100.101.1.2\n"


def test_tailnet_bind_on_tailscale_interface_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    make_profile("demo", token=None, config=TS_BIND)
    found = {"lo": "127.0.0.1", "tailscale0": "100.101.1.2"}
    monkeypatch.setattr("taos.dashboard.netif.list_ipv4_interfaces", lambda: found)

    assert prepare(DashboardOptions(profiles=("demo",))).host == "100.101.1.2"


@pytest.mark.parametrize("found", [{"eth0": "100.101.1.2"}, {"tailscale0": "100.101.9.9"}])
def test_tailnet_bind_not_on_tailscale_is_refused(
    monkeypatch: pytest.MonkeyPatch, found: dict[str, str]
) -> None:
    make_profile("demo", token=None, config=TS_BIND)
    monkeypatch.setattr("taos.dashboard.netif.list_ipv4_interfaces", lambda: found)

    with pytest.raises(DashboardError, match="interface"):
        prepare(DashboardOptions(profiles=("demo",)))


def test_unlistable_platform_warns_instead_of_passing_silently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_profile("demo", token=None, config=TS_BIND)
    monkeypatch.setattr("taos.dashboard.netif.list_ipv4_interfaces", lambda: None)

    plan = prepare(DashboardOptions(profiles=("demo",)))

    assert any("cannot list network interfaces" in w for w in plan.warnings)


def test_token_mode_does_not_check_interfaces(monkeypatch: pytest.MonkeyPatch) -> None:
    make_profile("demo", config="equity_allocation: 1000\ndashboard:\n  bind: 100.101.1.2\n")
    monkeypatch.setattr(
        "taos.dashboard.netif.list_ipv4_interfaces", lambda: {"eth0": "100.101.1.2"}
    )

    assert prepare(DashboardOptions(profiles=("demo",))).host == "100.101.1.2"
