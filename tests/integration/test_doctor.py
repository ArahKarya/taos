import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.config.profile import ProfilePaths, init_profile
from taos.doctor import CheckResult, DoctorReport, run_doctor

runner = CliRunner()
FAKE_KEY = "sk-ant-FAKE-doctor-value-000000001"
CHECK_NAMES = (
    "python",
    "config",
    "env_permissions",
    "secrets",
    "llm_pricing",
    "databases",
    "logs",
    "research",
)
PRICED = (
    "llm:\n  pricing:\n"
    "    claude-sonnet-5-5: {input_per_mtok: 3, output_per_mtok: 15}\n"
    "    claude-haiku-5-5: {input_per_mtok: 1, output_per_mtok: 5}\n"
)


def _init() -> ProfilePaths:
    return init_profile("demo").paths


def _set_env(paths: ProfilePaths, text: str) -> None:
    paths.env.write_text(text, encoding="utf-8")
    paths.env.chmod(0o600)


def _by_name(report: DoctorReport) -> dict[str, CheckResult]:
    return {check.name: check for check in report.checks}


def test_fresh_profile_passes_with_warning_for_missing_secret() -> None:
    _init()

    report = run_doctor("demo")

    checks = _by_name(report)
    assert tuple(checks) == CHECK_NAMES
    assert report.ok
    assert checks["secrets"].status == "warn"
    assert "ANTHROPIC_API_KEY" in checks["secrets"].detail
    assert checks["llm_pricing"].status == "warn"
    assert "claude-sonnet-5-5" in checks["llm_pricing"].detail
    assert all(c.status == "ok" for n, c in checks.items() if n not in {"secrets", "llm_pricing"})


def test_all_green_when_secret_and_pricing_present() -> None:
    paths = _init()
    paths.config.write_text(PRICED, encoding="utf-8")
    _set_env(paths, f"ANTHROPIC_API_KEY={FAKE_KEY}\n")

    report = run_doctor("demo")

    assert report.ok
    assert all(check.status == "ok" for check in report.checks)


def test_missing_secret_fails_outside_paper_mode() -> None:
    paths = _init()
    paths.config.write_text(
        "mode: shadow\nvenues:\n  binance: {type: ccxt, exchange: binance, market: spot}\n",
        encoding="utf-8",
    )
    _set_env(paths, f"ANTHROPIC_API_KEY={FAKE_KEY}\n")

    report = run_doctor("demo")

    secrets = _by_name(report)["secrets"]
    assert not report.ok
    assert secrets.status == "fail"
    assert "BINANCE_API_KEY" in secrets.detail
    assert "BINANCE_API_SECRET" in secrets.detail
    assert secrets.fix is not None


def test_old_python_fails() -> None:
    _init()

    report = run_doctor("demo", python_version=(3, 11, 9))

    python = _by_name(report)["python"]
    assert python.status == "fail"
    assert "3.11.9" in python.detail
    assert not report.ok


def test_invalid_config_fails_and_skips_secrets() -> None:
    paths = _init()
    paths.config.write_text("risk:\n  max_leverage: 0.5\n", encoding="utf-8")

    checks = _by_name(run_doctor("demo"))

    assert checks["config"].status == "fail"
    assert "risk.max_leverage" in checks["config"].detail
    assert checks["secrets"].status == "fail"
    assert "config" in checks["secrets"].detail


def test_loose_env_permissions_fail() -> None:
    paths = _init()
    paths.env.chmod(0o644)

    checks = _by_name(run_doctor("demo"))

    assert checks["env_permissions"].status == "fail"
    assert checks["env_permissions"].fix is not None
    assert "chmod 600" in checks["env_permissions"].fix
    assert checks["secrets"].status == "fail"


def test_missing_database_fails() -> None:
    paths = _init()
    paths.state_db.unlink()

    check = _by_name(run_doctor("demo"))["databases"]

    assert check.status == "fail"
    assert "state.db" in check.detail
    assert not paths.state_db.exists(), "doctor must not create databases"


def test_outdated_database_fails() -> None:
    paths = _init()
    conn = sqlite3.connect(paths.trades_db)
    conn.execute("DELETE FROM schema_version")
    conn.commit()
    conn.close()

    check = _by_name(run_doctor("demo"))["databases"]

    assert check.status == "fail"
    assert "trades.db" in check.detail


def test_unwritable_logs_fail() -> None:
    paths = _init()
    paths.logs.chmod(0o500)
    try:
        check = _by_name(run_doctor("demo"))["logs"]
    finally:
        paths.logs.chmod(0o700)

    assert check.status == "fail"


def test_missing_profile_suggests_init() -> None:
    report = run_doctor("ghost")

    checks = _by_name(report)
    assert not report.ok
    assert checks["config"].status == "fail"
    assert checks["config"].fix is not None
    assert "taos init ghost" in checks["config"].fix


def test_invalid_profile_name_is_a_failed_report() -> None:
    report = run_doctor("../etc")

    assert not report.ok
    assert report.checks[0].name == "profile"


# --- CLI -----------------------------------------------------------------------------------


def test_cli_table_and_exit_code_zero() -> None:
    paths = _init()
    paths.config.write_text(PRICED, encoding="utf-8")
    _set_env(paths, f"ANTHROPIC_API_KEY={FAKE_KEY}\n")

    result = runner.invoke(app, ["doctor", "--profile", "demo"])

    assert result.exit_code == 0, result.output
    assert result.output.count("✓") == len(CHECK_NAMES)
    assert "✗" not in result.output


def test_cli_exit_code_one_with_fix_hint() -> None:
    paths = _init()
    paths.env.chmod(0o644)

    result = runner.invoke(app, ["doctor", "--profile", "demo"])

    assert result.exit_code == 1
    assert "✗" in result.output
    assert "chmod 600" in result.output


def test_cli_json_output() -> None:
    _init()

    result = runner.invoke(app, ["doctor", "--profile", "demo", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["profile"] == "demo"
    assert [c["name"] for c in payload["checks"]] == list(CHECK_NAMES)
    assert {"name", "status", "detail", "fix"} <= set(payload["checks"][0])


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_cli_never_prints_secret_values(extra: list[str]) -> None:
    paths = _init()
    _set_env(paths, f"ANTHROPIC_API_KEY={FAKE_KEY}\nBINANCE_API_KEY={FAKE_KEY}x\n")
    paths.config.write_text("mode: live\n", encoding="utf-8")  # gagal: tanpa venue non-paper

    result = runner.invoke(app, ["doctor", "--profile", "demo", *extra])

    assert FAKE_KEY not in result.output


def test_cli_requires_profile() -> None:
    result = runner.invoke(app, ["doctor"])

    assert result.exit_code != 0


def test_doctor_does_not_create_profile(taos_home: Path) -> None:
    runner.invoke(app, ["doctor", "--profile", "ghost"])

    assert not (taos_home / "profiles" / "ghost").exists()


def test_pricing_check_skipped_when_config_invalid() -> None:
    paths = _init()
    paths.config.write_text("mode: nope\n", encoding="utf-8")

    assert _by_name(run_doctor("demo"))["llm_pricing"].detail.startswith("skipped")


def test_fallback_model_needs_pricing() -> None:
    paths = _init()
    paths.config.write_text(
        PRICED + "  fallback: {provider: openai_compat, model: gpt-x}\n", encoding="utf-8"
    )

    check = _by_name(run_doctor("demo"))["llm_pricing"]

    assert check.status == "warn"
    assert "gpt-x" in check.detail


# --- #59: profil live tanpa strategi LLM tidak butuh kunci LLM -----------------------------

_LIVE = "mode: shadow\nvenues:\n  binance: {type: ccxt, exchange: binance, market: spot}\n" + PRICED
_EXCHANGE = "BINANCE_API_KEY=k-fake-0001\nBINANCE_API_SECRET=s-fake-0001\n"


def _strategy(paths: ProfilePaths, mode: str) -> None:
    folder = paths.skills / "demo-strategy"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\nname: demo-strategy\ndescription: test\nversion: 1.0.0\nstatus: active\n"
        f"created_by: operator\ndecision_mode: {mode}\n"
        "signals:\n  - { type: ema_cross, fast: 20, slow: 50 }\n"
        "stop: { type: atr_stop, period: 14, mult: 2 }\n"
        "sizing: { type: risk_per_trade, pct: 0.5 }\n"
        'symbols: [BTC/USDT]\ntimeframe: 4h\nschedule: "5 */4 * * *"\n---\nbody\n',
        encoding="utf-8",
    )


def test_live_profile_with_script_strategies_only_warns_about_llm_key() -> None:
    paths = _init()
    paths.config.write_text(_LIVE, encoding="utf-8")
    _set_env(paths, _EXCHANGE)
    _strategy(paths, "script")

    report = run_doctor("demo")

    secrets = _by_name(report)["secrets"]
    assert report.ok, secrets
    assert secrets.status == "warn"
    assert "ANTHROPIC_API_KEY" in secrets.detail
    assert "taos chat" in secrets.detail


def test_active_llm_strategy_without_llm_key_fails() -> None:
    paths = _init()
    paths.config.write_text(_LIVE, encoding="utf-8")
    _set_env(paths, _EXCHANGE)
    _strategy(paths, "llm_filter")

    report = run_doctor("demo")

    secrets = _by_name(report)["secrets"]
    assert not report.ok
    assert secrets.status == "fail"
    assert "demo-strategy" in secrets.detail
