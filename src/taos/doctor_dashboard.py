"""Pemeriksaan `taos doctor` untuk dashboard (B58): mode akses dan TLS, tanpa isi kunci."""

import os
from datetime import UTC, datetime

from taos.config.profile import ProfilePaths
from taos.config.schema import DashboardConfig, TaosConfig
from taos.dashboard.tls import TlsError, TlsFiles, check, inspect
from taos.doctor_types import CheckResult
from taos.privsep import DASHBOARD_USER, Principal, principal, static_findings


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


def _tls(settings: DashboardConfig, dash: Principal | None = None) -> CheckResult | None:
    """`dash` = user dashboard terpisah (U3). Bila itu bukan user ini (doctor sebagai `taos` di
    ExecStartPre taos-run@), kunci dinilai untuk user dashboard tanpa dibaca, dan masalahnya
    hanya `warn`: berkas TLS milik dashboard tidak boleh menghentikan daemon trading."""
    if settings.tls_cert is None or settings.tls_key is None:
        return None
    files = TlsFiles(settings.tls_cert, settings.tls_key)
    now = datetime.now(UTC)
    other = dash if dash is not None and dash.uid != os.geteuid() else None
    try:
        if other is not None:
            found = inspect(files, now=now, allowed_hosts=settings.allowed_hosts,
                            key_owner=other.uid)  # fmt: skip
        else:
            found = check(files, now=now, allowed_hosts=settings.allowed_hosts)
    except TlsError as exc:
        if other is None:
            return CheckResult("dashboard:tls", "fail", str(exc))
        return CheckResult(
            "dashboard:tls", "warn", f"{exc} ({other.name}); the dashboard will refuse to start",
            f"sudo chown {other.name}: {files.key} && sudo chmod 600 {files.key};"
            f" the folder must be traversable by {other.name}",
        )  # fmt: skip
    days = (found.not_after - now).days
    until = (
        f"valid until {found.not_after.date().isoformat()} ({days} days left)"
        f" for {', '.join(found.names)}"
    )
    if other is not None:
        until += f"; key owned by {other.name} (key/cert pair is checked when the dashboard starts)"
    if found.warnings:
        return CheckResult("dashboard:tls", "warn", f"{until}; {'; '.join(found.warnings)}")
    return CheckResult("dashboard:tls", "ok", until)


def privsep_check(paths: ProfilePaths, who: Principal | None) -> CheckResult:
    """U3 (B60): user dashboard tidak bisa membaca .env / menyambung ke rpc.sock, bisa membaca
    journal hanya-baca dan menyambung ke rpc-ui.sock. Hanya `warn`: trading tidak bergantung."""
    if who is None:
        return CheckResult(
            "dashboard:privsep", "warn",
            f"user {DASHBOARD_USER} does not exist: the dashboard is not privilege-separated and"
            " web actions stay disabled", "sudo deploy/provision-dashboard-user.sh",
        )  # fmt: skip
    failed = [f for f in static_findings(paths, who) if not f.ok]
    if failed:
        detail = "; ".join(f"{f.name}: {f.detail}" for f in failed)
        return CheckResult("dashboard:privsep", "warn", detail,
                           "sudo deploy/provision-dashboard-user.sh")  # fmt: skip
    return CheckResult(
        "dashboard:privsep", "ok",
        f"{who.name} cannot read .env or reach rpc.sock; journals read-only; rpc-ui.sock reachable",
        f"verify for real: sudo -u {who.name} TAOS_HOME={paths.root.parent.parent}"
        f" taos dashboard-check-access --profile {paths.name}",
    )  # fmt: skip


def dashboard_checks(
    config: TaosConfig | None, paths: ProfilePaths | None = None
) -> tuple[CheckResult, ...]:
    if config is None:
        return ()
    tailnet = config.dashboard.auth == "tailnet"
    dash = principal(DASHBOARD_USER) if tailnet else None
    found = [_auth(config.dashboard), _tls(config.dashboard, dash)]
    if paths is not None and tailnet:
        found.append(privsep_check(paths, dash))
    return tuple(c for c in found if c is not None)
