"""`taos autopilot status|off --profile P` (A1, B66)."""

import json

from typer.testing import CliRunner

from taos.autopilot.store import AutopilotStore, sync_state
from taos.cli import app
from taos.config.profile import init_profile

runner = CliRunner()


def test_status_before_any_run_is_read_only() -> None:
    paths = init_profile("demo").paths
    before = paths.state_db.read_bytes() if paths.state_db.exists() else None

    result = runner.invoke(app, ["autopilot", "status", "--profile", "demo", "--json"])

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["state"] == "off"
    after = paths.state_db.read_bytes() if paths.state_db.exists() else None
    assert after == before


def test_off_is_immediate_and_recorded() -> None:
    paths = init_profile("demo").paths
    store = AutopilotStore(paths.state_db, "demo")
    sync_state(store, True)

    result = runner.invoke(app, ["autopilot", "off", "--profile", "demo"])

    assert result.exit_code == 0, result.output
    state = store.state()
    assert state is not None
    assert (state.state, state.reason) == ("off", "turned off from the CLI")
    status = runner.invoke(app, ["autopilot", "status", "--profile", "demo"])
    assert "autopilot off" in status.output
    assert "off - applied: on -> off" in status.output


def test_unknown_profile_fails() -> None:
    result = runner.invoke(app, ["autopilot", "status", "--profile", "nope"])

    assert result.exit_code == 1
