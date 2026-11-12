"""`taos dashboard` B58: mode tailnet (bind ketat, tanpa token) dan TLS opsional."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.dashboard.command import DashboardError, DashboardOptions, prepare
from tests.integration.dashboard.seed import make_profile
from tests.unit.dashboard.certs import write_cert

runner = CliRunner()
TAILNET = "equity_allocation: 1000\ndashboard:\n  auth: tailnet\n"


def test_tailnet_mode_needs_no_token_files() -> None:
    make_profile("demo", token=None, config=TAILNET)

    plan = prepare(DashboardOptions(profiles=("demo",)))

    assert plan.app.tailnet
    assert any("NO login" in line for line in plan.banner())


@pytest.mark.parametrize("bind", ["192.168.1.10", "10.0.0.2", "0.0.0.0", "::"])  # noqa: S104
def test_tailnet_mode_refuses_non_tailscale_bind_even_with_flags(bind: str) -> None:
    make_profile("demo", token=None, config=TAILNET)

    with pytest.raises(DashboardError, match="tailnet"):
        prepare(DashboardOptions(profiles=("demo",), bind=bind, allow_wildcard=True))


@pytest.mark.parametrize("bind", ["127.0.0.1", "100.101.1.2", "::1"])
def test_tailnet_mode_allows_loopback_and_tailscale_bind(
    bind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gladi Linux: di Linux pemeriksaan antarmuka benar-benar berjalan (netif), dan 100.101.1.2
    # tidak ada di mesin test -> DashboardError. Antarmuka Tailscale ditiru; aturannya sendiri
    # diuji di tests/unit/dashboard/test_netif.py.
    monkeypatch.setattr(
        "taos.dashboard.netif.list_ipv4_interfaces", lambda: {"tailscale0": "100.101.1.2"}
    )
    make_profile("demo", token=None, config=TAILNET)

    assert prepare(DashboardOptions(profiles=("demo",), bind=bind)).host == bind


def test_token_mode_banner_mentions_the_token() -> None:
    make_profile("demo")

    plan = prepare(DashboardOptions(profiles=("demo",)))

    assert not plan.app.tailnet
    assert any("token" in line for line in plan.banner())


def _tls_config(cert: Path, key: Path) -> str:
    return f"equity_allocation: 1000\ndashboard:\n  tls_cert: {cert}\n  tls_key: {key}\n"


def test_tls_plan_uses_https_and_starts_the_provider(tmp_path: Path) -> None:
    cert, key = write_cert(tmp_path)
    make_profile("demo", config=_tls_config(cert, key))

    plan = prepare(DashboardOptions(profiles=("demo",)))

    assert plan.url.startswith("https://")
    assert plan.app.tls is not None


def test_tls_problems_refuse_start(tmp_path: Path) -> None:
    cert, key = write_cert(tmp_path, key_mode=0o644)
    make_profile("demo", config=_tls_config(cert, key))

    with pytest.raises(DashboardError, match="chmod 600"):
        prepare(DashboardOptions(profiles=("demo",)))


def test_cli_prints_no_login_warning_in_tailnet_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    make_profile("demo", token=None, config=TAILNET)
    monkeypatch.setattr("taos.dashboard.command.serve", lambda _plan: None)

    result = runner.invoke(app, ["dashboard", "--profile", "demo"])

    assert result.exit_code == 0, result.output
    assert "NO login" in result.output
    assert "Tailscale" in result.output


def test_profiles_with_differing_dashboard_settings_refuse_to_start() -> None:
    make_profile("aaa", token=None, config=TAILNET)
    make_profile("bbb", config="equity_allocation: 1000\n")  # auth token (bawaan)

    with pytest.raises(DashboardError) as caught:
        prepare(DashboardOptions(profiles=("aaa", "bbb")))

    message = str(caught.value)
    assert "aaa" in message
    assert "bbb" in message
    assert "auth" in message


def test_unset_equals_default_when_comparing_profiles() -> None:
    make_profile("aaa", config="equity_allocation: 1000\ndashboard:\n  port: 8787\n")
    make_profile(
        "bbb", config="equity_allocation: 1000\n", token="bbb-token-0123456789-abcdefghijk"
    )

    plan = prepare(DashboardOptions(profiles=("aaa", "bbb")))

    assert plan.port == 8787


def test_banner_prints_effective_settings() -> None:
    make_profile("demo", token=None, config=TAILNET + "  trust_loopback: true\n")

    lines = "\n".join(prepare(DashboardOptions(profiles=("demo",))).banner())

    assert "auth=tailnet" in lines
    assert "trust_loopback=true" in lines
    assert "bind=127.0.0.1:8787" in lines
    assert "tls=off" in lines
