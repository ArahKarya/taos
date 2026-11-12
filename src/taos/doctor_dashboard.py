"""Pemeriksaan `taos doctor` untuk dashboard (B58): mode akses dan TLS, tanpa isi kunci."""

from datetime import UTC, datetime

from taos.config.schema import DashboardConfig, TaosConfig
from taos.dashboard.tls import TlsError, TlsFiles, check
from taos.doctor_types import CheckResult


def _auth(settings: DashboardConfig) -> CheckResult | None:
    if settings.auth == "token":
        return None  # perilaku bawaan tidak berubah: tidak ada baris tambahan
    peers = ", ".join(settings.allowed_peers)
    scope = f"only {peers} (+ loopback)" if peers else "any device on the tailnet"
    return CheckResult(
        "dashboard:auth",
        "warn",
        f"tailnet mode: the dashboard has NO login and is protected only by Tailscale membership"
        f" ({scope}); keep IPAddressAllow in the systemd unit at loopback + 100.64.0.0/10",
        "set dashboard.allowed_peers to your own devices (`tailscale status`)"
        if not peers
        else None,
    )


def _tls(settings: DashboardConfig) -> CheckResult | None:
    if settings.tls_cert is None or settings.tls_key is None:
        return None
    files = TlsFiles(settings.tls_cert, settings.tls_key)
    try:
        found = check(files, now=datetime.now(UTC), allowed_hosts=settings.allowed_hosts)
    except TlsError as exc:
        return CheckResult("dashboard:tls", "fail", str(exc))
    days = (found.not_after - datetime.now(UTC)).days
    until = (
        f"valid until {found.not_after.date().isoformat()} ({days} days left)"
        f" for {', '.join(found.names)}"
    )
    if found.warnings:
        return CheckResult("dashboard:tls", "warn", f"{until}; {'; '.join(found.warnings)}")
    return CheckResult("dashboard:tls", "ok", until)


def dashboard_checks(config: TaosConfig | None) -> tuple[CheckResult, ...]:
    if config is None:
        return ()
    found = (_auth(config.dashboard), _tls(config.dashboard))
    return tuple(c for c in found if c is not None)
