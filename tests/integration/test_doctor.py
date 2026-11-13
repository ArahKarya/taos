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
    "research_browser",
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


# --- #68: doctor --live memeriksa LLM (9router, B25) --------------------------------------

import httpx  # noqa: E402

_ROUTER = (
    "llm:\n  provider: openai_compat\n  base_url: http://127.0.0.1:20128\n"
    "  model: cc/claude-sonnet-5-5\n"
    "  aux: {summarize: cc/claude-haiku-4-5-20251001, compress: cc/claude-haiku-4-5-20251001}\n"
    "  pricing:\n"
    "    cc/claude-sonnet-5-5: {input_per_mtok: 0, output_per_mtok: 0}\n"
    "    cc/claude-haiku-4-5-20251001: {input_per_mtok: 0, output_per_mtok: 0}\n"
)
_ROUTER_KEY = "sk-fake-router-key-000000000001"


_OFFERED = ("cc/claude-sonnet-5-5", "cc/claude-haiku-4-5-20251001")


def _router(
    status: int = 200, models: tuple[str, ...] = _OFFERED
) -> tuple[httpx.Client, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json={"data": [{"id": m} for m in models]})

    return httpx.Client(transport=httpx.MockTransport(handle)), seen


def _llm_check(report: DoctorReport) -> CheckResult:
    return _by_name(report)["llm_live"]


def test_live_llm_check_passes_for_9router() -> None:
    paths = _init()
    paths.config.write_text(_ROUTER, encoding="utf-8")
    _set_env(paths, f"OPENAI_API_KEY={_ROUTER_KEY}\n")
    client, seen = _router()

    check = _llm_check(run_doctor("demo", live=True, llm_http=client))

    assert check.status == "ok", check
    assert "cc/claude-sonnet-5-5" in check.detail
    assert str(seen[0].url) == "http://127.0.0.1:20128/v1/models"
    assert seen[0].headers["authorization"] == f"Bearer {_ROUTER_KEY}"


def test_live_llm_check_reports_rejected_key_without_leaking_it() -> None:
    paths = _init()
    paths.config.write_text(_ROUTER, encoding="utf-8")
    _set_env(paths, f"OPENAI_API_KEY={_ROUTER_KEY}\n")
    client, _seen = _router(status=401)

    check = _llm_check(run_doctor("demo", live=True, llm_http=client))

    assert check.status == "fail"
    assert "rejected" in check.detail
    assert _ROUTER_KEY not in f"{check.detail} {check.fix}"


def test_live_llm_check_flags_unknown_model_and_missing_price() -> None:
    paths = _init()
    paths.config.write_text(
        "mode: shadow\nvenues:\n  binance: {type: ccxt, exchange: binance, market: spot}\n"
        + _ROUTER.replace("cc/claude-haiku-4-5-20251001: {input_per_mtok: 0,"
                                           " output_per_mtok: 0}\n", ""),
        encoding="utf-8",
    )  # fmt: skip
    _set_env(paths, f"OPENAI_API_KEY={_ROUTER_KEY}\n")
    client, _seen = _router(models=("cc/claude-haiku-4-5-20251001",))

    check = _llm_check(run_doctor("demo", live=True, llm_http=client))

    assert check.status == "fail"
    assert "not offered: cc/claude-sonnet-5-5" in check.detail
    assert "no price: cc/claude-haiku-4-5-20251001" in check.detail


def test_live_llm_check_unreachable_endpoint() -> None:
    paths = _init()
    paths.config.write_text(_ROUTER, encoding="utf-8")
    _set_env(paths, f"OPENAI_API_KEY={_ROUTER_KEY}\n")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    check = _llm_check(run_doctor("demo", live=True, llm_http=client))

    assert check.status == "fail"
    assert "unreachable" in check.detail


def test_live_llm_check_without_key_is_skipped_as_warning() -> None:
    paths = _init()
    paths.config.write_text(_ROUTER, encoding="utf-8")
    client, seen = _router()

    check = _llm_check(run_doctor("demo", live=True, llm_http=client))

    assert check.status == "warn"
    assert seen == []


def test_pending_migration_only_warns() -> None:
    """#82: upgrade membawa migrasi baru; `taos run` menerapkannya, doctor (ExecStartPre di Pi)
    tidak boleh menghalangi layanan start."""
    paths = _init()
    conn = sqlite3.connect(paths.state_db)
    conn.execute(
        "DELETE FROM schema_version WHERE version = (SELECT MAX(version) FROM schema_version)"
    )
    conn.commit()
    conn.close()

    report = run_doctor("demo")
    check = _by_name(report)["databases"]

    assert check.status == "warn"
    assert "state.db" in check.detail
    assert "migrated" in check.detail


@pytest.mark.parametrize("weak", ["short-secret", "a" * 40])
def test_weak_webhook_secret_fails(weak: str) -> None:
    """Review B54 LOW-3: doctor memeriksa panjang dan keragaman WEBHOOK_SECRET."""
    paths = _init()
    paths.config.write_text(PRICED + "webhook:\n  enabled: true\n", encoding="utf-8")
    _set_env(paths, f"ANTHROPIC_API_KEY={FAKE_KEY}\nWEBHOOK_SECRET={weak}\n")

    secrets = _by_name(run_doctor("demo"))["secrets"]

    assert secrets.status == "fail"
    assert "WEBHOOK_SECRET" in secrets.detail
    assert weak not in secrets.detail
    assert secrets.fix is not None
    assert "openssl rand -hex 32" in secrets.fix


def test_strong_webhook_secret_passes() -> None:
    paths = _init()
    paths.config.write_text(PRICED + "webhook:\n  enabled: true\n", encoding="utf-8")
    _set_env(paths, f"ANTHROPIC_API_KEY={FAKE_KEY}\nWEBHOOK_SECRET={'0123456789abcdef' * 4}\n")

    assert _by_name(run_doctor("demo"))["secrets"].status == "ok"
