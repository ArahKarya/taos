import runpy
import sys
from importlib.metadata import version
from pathlib import Path

import pytest
from typer.testing import CliRunner

import taos
from taos.cli import app

runner = CliRunner()


def test_version_option_prints_package_version() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == f"taos {taos.__version__}"


def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])

    assert result.exit_code == 0
    assert "Usage" in result.stdout


def test_package_version_matches_distribution_metadata() -> None:
    assert taos.__version__ == version("taos")


def test_module_is_runnable_with_python_dash_m(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["taos", "--version"])

    with pytest.raises(SystemExit) as exc_info:
        runpy.run_module("taos", run_name="__main__")

    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"taos {taos.__version__}"


def test_dashboard_check_access_names_taos_home_when_the_profile_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gladi Linux: `sudo -u taos-dash taos dashboard-check-access` (runbook/unit) membuang
    # TAOS_HOME (sudo env_reset), jadi profil dicari di ~taos-dash/.taos dan SEMUA baris FAIL
    # seolah pemisahan hak rusak. Kini: satu error jelas yang menyebut TAOS_HOME.
    monkeypatch.setenv("TAOS_HOME", str(tmp_path / "home"))

    result = runner.invoke(app, ["dashboard-check-access", "--profile", "nope"])

    assert result.exit_code == 1
    assert "TAOS_HOME" in result.output
    assert "FAIL" not in result.output
