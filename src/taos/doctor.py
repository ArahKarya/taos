"""`taos doctor`: pemeriksaan offline sebuah profil (F0-B, tanpa jaringan).

Doctor hanya membaca. Ia tidak membuat profil, DB, atau file log, dan tidak pernah mencetak
nilai rahasia; yang dilaporkan hanya nama kunci.
"""

import contextlib
import sqlite3
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, ProfilePaths, profile_paths
from taos.config.schema import TaosConfig, VenueConfig
from taos.config.secrets import (
    Secrets,
    SecretsError,
    llm_secrets,
    load_secrets,
    required_secrets,
)
from taos.doctor_browser import check_browser
from taos.doctor_dashboard import dashboard_checks
from taos.doctor_hyperliquid import (
    InfoFactory,
    check_hyperliquid_live,
    check_hyperliquid_offline,
    hyperliquid_venues,
)
from taos.doctor_llm import check_llm_live
from taos.doctor_public import (
    PublicFactory,
    check_public_live,
    check_public_offline,
    default_public_factory,
    public_venues,
)
from taos.doctor_types import CheckResult
from taos.journal import db
from taos.research.health import channel_statuses
from taos.skills.loader import load_strategies
from taos.venues.binance import BinanceVenue, RawBinance
from taos.venues.binance_setup import API_KEY, API_SECRET, build_client, live_checks
from taos.venues.hyperliquid_setup import info_poster
from taos.webhook.protocol import secret_problem

MIN_PYTHON = (3, 12)


@dataclass(frozen=True)
class DoctorReport:
    profile: str
    checks: tuple[CheckResult, ...]

    @property
    def ok(self) -> bool:
        return all(check.status != "fail" for check in self.checks)


ClientFactory = Callable[[VenueConfig, Secrets], RawBinance]


def run_doctor(  # noqa: PLR0913 - keyword-only, injeksi test
    profile: str,
    *,
    python_version: tuple[int, int, int] | None = None,
    live: bool = False,
    client_factory: ClientFactory = build_client,
    llm_http: httpx.Client | None = None,
    hl_info_factory: InfoFactory = info_poster,
    public_factory: PublicFactory = default_public_factory,
) -> DoctorReport:
    try:
        paths = profile_paths(profile)
    except ProfileError as exc:
        return DoctorReport(profile, (CheckResult("profile", "fail", str(exc)),))
    version = python_version or (sys.version_info[0], sys.version_info[1], sys.version_info[2])
    config_check, config = _check_config(paths)
    env_check = _check_env_permissions(paths)
    checks = (
        _check_python(version),
        config_check,
        env_check,
        _check_secrets(paths, config, env_ok=env_check.status == "ok"),
        _check_pricing(paths, config),
        _check_databases(paths),
        _check_logs(paths),
        _check_research(paths, config),
        check_browser(config),
        *check_hyperliquid_offline(paths, config),
        *check_public_offline(config),
        *dashboard_checks(config, paths),
        *_check_autopilot(config),
    )
    if live and config is not None:
        checks = (*checks, *_check_venues_live(paths, config, client_factory))
        checks = (*checks, *check_hyperliquid_live(paths, config, hl_info_factory))
        checks = (*checks, *check_public_live(config, public_factory))
        checks = (*checks, _llm_live(paths, config, llm_http))
    return DoctorReport(profile, checks)


def mode_checks(paths: ProfilePaths, config: TaosConfig) -> tuple[CheckResult, ...]:
    """Pemeriksaan offline yang bergantung pada `config.mode`, untuk config yang diberikan.

    U5 (B63): promosi dari web menilainya untuk config dengan mode TARGET (fungsi pemeriksaan
    yang sama dengan `run_doctor`, tanpa jaringan, tidak pernah menampilkan nilai rahasia)."""
    env_check = _check_env_permissions(paths)
    return (
        env_check,
        _check_secrets(paths, config, env_ok=env_check.status == "ok"),
        _check_pricing(paths, config),
        *check_hyperliquid_offline(paths, config),
        *check_public_offline(config),
    )


def _llm_live(paths: ProfilePaths, config: TaosConfig, http: httpx.Client | None) -> CheckResult:
    if http is not None:
        return check_llm_live(paths, config, http)
    # Tanpa proxy dari lingkungan: endpoint 9router lokal di Pi (B25).
    with httpx.Client(trust_env=False) as client:
        return check_llm_live(paths, config, client)


def _check_venues_live(
    paths: ProfilePaths, config: TaosConfig, client_factory: ClientFactory
) -> tuple[CheckResult, ...]:
    """`--live`: jaringan, jam, kunci, izin withdraw, dan stop per simbol (F3-1, FR-CLI-01)."""
    venues = {
        n: v for n, v in config.venues.items() if v.type == "ccxt" and v.exchange == "binance"
    }
    if not venues:
        if hyperliquid_venues(config) or public_venues(config):
            return ()  # dilaporkan check_hyperliquid_live / check_public_live
        return (CheckResult("venue_live", "ok", "no live venue configured (paper only)"),)
    try:
        secrets = load_secrets(paths.env)
    except SecretsError as exc:
        return (CheckResult("venue_live", "fail", str(exc)),)
    results: list[CheckResult] = []
    for name, venue_config in venues.items():
        if not {API_KEY, API_SECRET} <= secrets.available():
            results.append(CheckResult(f"{name}:keys", "fail", f"missing {API_KEY}/{API_SECRET}",
                                       f"add them to {paths.env}"))  # fmt: skip
            continue
        client = client_factory(venue_config, secrets)
        symbols = tuple(config.risk.allowlist.get(name, ()))
        venue = BinanceVenue(name, client, symbols)
        label = f"{name}{' (testnet)' if venue_config.testnet else ''}"
        for check in live_checks(venue, client, venue_config, symbols):
            results.append(CheckResult(f"{label}:{check.name}", check.status, check.detail))
    return tuple(results)


def _check_python(version: tuple[int, int, int]) -> CheckResult:
    shown = ".".join(str(part) for part in version)
    if version[:2] >= MIN_PYTHON:
        return CheckResult("python", "ok", f"Python {shown}")
    required = ".".join(str(part) for part in MIN_PYTHON)
    return CheckResult(
        "python", "fail", f"Python {shown} < {required}", f"install Python >= {required}"
    )


def _check_config(paths: ProfilePaths) -> tuple[CheckResult, TaosConfig | None]:
    if not paths.config.exists():
        return (
            CheckResult(
                "config",
                "fail",
                f"profile '{paths.name}' not found ({paths.config} missing)",
                f"taos init {paths.name}",
            ),
            None,
        )
    try:
        config = load_config(paths.config)
    except ConfigError as exc:
        return CheckResult("config", "fail", str(exc), f"edit {paths.config}"), None
    return CheckResult("config", "ok", f"valid, mode={config.mode}"), config


def _check_env_permissions(paths: ProfilePaths) -> CheckResult:
    if not paths.env.exists():
        return CheckResult(
            "env_permissions", "fail", f"{paths.env} missing", f"taos init {paths.name} --force"
        )
    mode = paths.env.stat().st_mode & 0o777
    if mode & 0o077:
        return CheckResult(
            "env_permissions", "fail", f".env is {mode:03o}", f"chmod 600 {paths.env}"
        )
    return CheckResult("env_permissions", "ok", f".env is {mode:03o}")


def _check_secrets(paths: ProfilePaths, config: TaosConfig | None, *, env_ok: bool) -> CheckResult:
    if config is None:
        return CheckResult("secrets", "fail", "skipped: config is invalid or missing")
    if not env_ok:
        return CheckResult("secrets", "fail", "skipped: .env is missing or not private")
    try:
        secrets = load_secrets(paths.env)
    except SecretsError as exc:
        return CheckResult("secrets", "fail", str(exc), f"edit {paths.env}")
    needed = required_secrets(config)
    missing = sorted(needed - secrets.available())
    weak = _weak_webhook_secret(config, secrets)
    if weak is not None or not missing:
        names = ", ".join(sorted(needed)) or "none required"
        return weak or CheckResult("secrets", "ok", f"present: {names}")
    fix = f"fill them in {paths.env}"
    llm_only = set(missing) <= llm_secrets(config)
    llm_users = _llm_strategies(paths)
    if config.mode != "paper" and not (llm_only and not llm_users):
        detail = f"missing: {', '.join(missing)}"
        if llm_only:
            detail += f" (needed by active LLM strategies: {', '.join(llm_users)})"
        return CheckResult("secrets", "fail", detail, fix)
    # Di paper belum ada order nyata, dan tanpa strategi LLM aktif `taos run` tidak memanggil
    # LLM (#59: profil live script-only harus bisa lulus doctor sebelum layanan start).
    note = " (needed for taos chat and LLM strategies)" if llm_only else ""
    return CheckResult("secrets", "warn", f"missing: {', '.join(missing)}{note}", fix)


def _weak_webhook_secret(config: TaosConfig, secrets: Secrets) -> CheckResult | None:
    """B54 LOW-3: rahasia webhook pendek/berulang = gagal (isinya tidak pernah ditampilkan)."""
    if not config.webhook.enabled or not secrets.has("WEBHOOK_SECRET"):
        return None
    problem = secret_problem(secrets.get("WEBHOOK_SECRET"))
    if problem is None:
        return None
    return CheckResult(
        "secrets", "fail", problem, "replace it; generate one with: openssl rand -hex 32"
    )


def _llm_strategies(paths: ProfilePaths) -> list[str]:
    """Strategi aktif yang memanggil LLM; strategi yang gagal dimuat dilewati `taos run`."""
    return sorted(
        s.spec.name for s in load_strategies(paths.skills).active()
        if s.spec.decision_mode != "script"
    )  # fmt: skip


def _check_pricing(paths: ProfilePaths, config: TaosConfig | None) -> CheckResult:
    if config is None:
        return CheckResult("llm_pricing", "warn", "skipped: config is invalid or missing")
    llm = config.llm
    used = {llm.model, *llm.aux.values()}
    if llm.fallback is not None:
        used.add(llm.fallback.model)
    missing = sorted(used - set(llm.pricing))
    if not missing:
        return CheckResult("llm_pricing", "ok", f"priced: {', '.join(sorted(used))}")
    # Tanpa harga, biaya dicatat 0; penegakan budget (F4) akan mewajibkannya.
    return CheckResult(
        "llm_pricing",
        "warn",
        f"no price for: {', '.join(missing)} (cost recorded as 0)",
        f"add llm.pricing entries in {paths.config}",
    )


def _check_databases(paths: ProfilePaths) -> CheckResult:
    problems: list[str] = []
    pending: list[str] = []
    targets: tuple[tuple[Path, db.DatabaseKind], ...] = (
        (paths.trades_db, "trades"),
        (paths.state_db, "state"),
    )
    for path, kind in targets:
        problem, behind = _database_problem(path, kind)
        if problem and behind:
            pending.append(f"{path.name}: {problem}")
        elif problem:
            problems.append(f"{path.name}: {problem}")
    if problems:
        return CheckResult(
            "databases", "fail", "; ".join(problems), f"taos init {paths.name} --force"
        )
    if pending:
        # Migrasi tertunda setelah upgrade: `taos run` menerapkannya saat start (#82).
        detail = "; ".join(pending) + " (migrated automatically when taos run starts)"
        return CheckResult("databases", "warn", detail)
    return CheckResult("databases", "ok", "trades.db and state.db are up to date")


def _database_problem(path: Path, kind: db.DatabaseKind) -> tuple[str | None, bool]:
    """(masalah, hanya_tertinggal): tertinggal = versi > 0 tapi di bawah kode, aman dimigrasi."""
    if not path.exists():
        return "missing", False
    try:
        # mode=ro: doctor tidak boleh membuat atau mengubah DB.
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        try:
            status = db.migration_status(conn, kind)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return f"unreadable ({exc})", False
    if status.is_current:
        return None, False
    detail = f"schema version {status.current}, expected {status.latest}"
    # Versi 0 dengan file ada = tanpa catatan migrasi (rusak); lebih baru = ditolak runtime.
    return detail, 0 < status.current < status.latest


def _check_logs(paths: ProfilePaths) -> CheckResult:
    if not paths.logs.is_dir():
        return CheckResult("logs", "fail", f"{paths.logs} missing", f"mkdir -m 700 {paths.logs}")
    try:
        with tempfile.TemporaryFile(dir=paths.logs):
            pass
    except OSError as exc:
        return CheckResult(
            "logs", "fail", f"not writable ({exc.strerror})", f"chmod u+w {paths.logs}"
        )
    return CheckResult("logs", "ok", f"{paths.logs} is writable")


def _check_autopilot(config: TaosConfig | None) -> tuple[CheckResult, ...]:
    """A1: autopilot menyala tanpa Telegram = halt/aksi hanya terlihat di log (peringatan)."""
    if config is None or not config.autopilot.enabled:
        return ()
    if config.gateway.telegram.allowed_user_ids:
        return (CheckResult("autopilot", "ok", "on; notices go to Telegram"),)
    return (CheckResult("autopilot", "warn", "on, but Telegram is not configured: halts and"
                        " actions are only in the daemon log",
                        "set gateway.telegram.allowed_user_ids"),)  # fmt: skip


def _check_research(paths: ProfilePaths, config: TaosConfig | None) -> CheckResult:
    """Status saluran riset tanpa jaringan (#24, docs/06 R15)."""
    if config is None:
        return CheckResult("research", "warn", "skipped: config is invalid or missing")
    available: frozenset[str] = frozenset()
    # Masalah rahasia dilaporkan pemeriksaan `secrets`; di sini cukup dianggap tidak ada.
    with contextlib.suppress(SecretsError):
        available = load_secrets(paths.env).available()
    statuses = channel_statuses(paths, config, available)
    detail = "; ".join(f"{s.channel}: {s.status} ({s.detail})" for s in statuses)
    if any(s.status in {"cooldown", "degraded"} for s in statuses):
        return CheckResult("research", "warn", detail, "wait for the cooldown or check the source")
    return CheckResult("research", "ok", detail)


def render_table(report: DoctorReport) -> str:
    icons = {"ok": "✓", "warn": "!", "fail": "✗"}
    width = max(len(check.name) for check in report.checks)
    lines = [f"taos doctor — profile '{report.profile}'"]
    for check in report.checks:
        lines.append(f"  {icons[check.status]} {check.name.ljust(width)}  {check.detail}")
        if check.fix and check.status != "ok":
            lines.append(f"    {' ' * width}  -> {check.fix}")
    verdict = "all checks passed" if report.ok else "some checks failed"
    lines.append(verdict)
    return "\n".join(lines)


def report_to_dict(report: DoctorReport) -> dict[str, object]:
    return {
        "profile": report.profile,
        "ok": report.ok,
        "checks": [
            {"name": c.name, "status": c.status, "detail": c.detail, "fix": c.fix}
            for c in report.checks
        ],
    }
