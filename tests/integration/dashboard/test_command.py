"""`taos dashboard`: pilihan profil, bind, dan penolakan start tanpa token (#135)."""

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.dashboard import command
from taos.dashboard.command import DashboardError, DashboardOptions, prepare
from tests.integration.dashboard.seed import make_profile

runner = CliRunner()


def test_refuses_to_start_without_token() -> None:
    make_profile("demo", token=None)

    with pytest.raises(DashboardError, match="DASHBOARD_TOKEN"):
        prepare(DashboardOptions(profiles=("demo",)))


def test_refuses_blank_or_short_token() -> None:
    make_profile("demo", token="")
    make_profile("short", token="abc")

    with pytest.raises(DashboardError, match="DASHBOARD_TOKEN"):
        prepare(DashboardOptions(profiles=("demo",)))
    with pytest.raises(DashboardError, match="at least"):
        prepare(DashboardOptions(profiles=("short",)))


def test_refuses_when_any_selected_profile_lacks_token() -> None:
    make_profile("demo")
    make_profile("bare", token=None)

    with pytest.raises(DashboardError, match="bare"):
        prepare(DashboardOptions(profiles=("demo", "bare")))


def test_default_bind_is_loopback() -> None:
    make_profile("demo")

    plan = prepare(DashboardOptions(profiles=("demo",)))

    assert (plan.host, plan.port) == ("127.0.0.1", 8787)


def test_config_may_bind_tailscale_and_port() -> None:
    make_profile(
        "demo", config="equity_allocation: 1000\ndashboard:\n  bind: 100.101.1.2\n  port: 9000\n"
    )

    plan = prepare(DashboardOptions(profiles=("demo",)))

    assert (plan.host, plan.port) == ("100.101.1.2", 9000)


def test_config_cannot_bind_lan_or_wildcard() -> None:
    make_profile("demo", config="equity_allocation: 1000\ndashboard:\n  bind: 0.0.0.0\n")

    with pytest.raises(DashboardError, match="--bind"):
        prepare(DashboardOptions(profiles=("demo",)))


def test_explicit_bind_and_port_override_config() -> None:
    make_profile("demo")

    plan = prepare(DashboardOptions(profiles=("demo",), bind="192.168.1.5", port=8000))

    assert (plan.host, plan.port) == ("192.168.1.5", 8000)


def test_explicit_bind_must_be_an_ip() -> None:
    make_profile("demo")

    with pytest.raises(DashboardError, match="IP"):
        prepare(DashboardOptions(profiles=("demo",), bind="evil.example"))


def test_all_selects_every_profile() -> None:
    make_profile("alpha")
    make_profile("beta")

    plan = prepare(DashboardOptions(all_profiles=True))

    assert plan.app.profiles == ("alpha", "beta")


def test_no_profile_selected_is_an_error() -> None:
    with pytest.raises(DashboardError, match="--profile"):
        prepare(DashboardOptions())


def test_cli_refusal_message_and_exit_code() -> None:
    make_profile("demo", token=None)

    result = runner.invoke(app, ["dashboard", "--profile", "demo"])

    assert result.exit_code == 1
    assert "DASHBOARD_TOKEN" in result.output


def test_cli_serves_with_resolved_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    make_profile("demo")
    served: list[tuple[str, int]] = []
    monkeypatch.setattr(command, "serve", lambda plan: served.append((plan.host, plan.port)))

    result = runner.invoke(app, ["dashboard", "-p", "demo", "--port", "9999"])

    assert result.exit_code == 0, result.output
    assert served == [("127.0.0.1", 9999)]
    assert "127.0.0.1:9999" in result.output
