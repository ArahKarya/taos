"""Cek pemisahan hak U3 (B60) dan sandbox unit dashboard yang berjalan sungguhan."""

import re
from pathlib import Path

from rh_common import HOME, PROFILES, TAOS, guarded, rpc, sh, taos_cli


def _check_access(profile: str) -> tuple[bool, str]:
    done = taos_cli("dashboard-check-access", "--profile", profile, user="taos-dash")
    lines = [ln for ln in done.stdout.splitlines() if ln.strip()]
    failed = [ln for ln in lines if not ln.startswith("ok")]
    return done.returncode == 0 and len(lines) >= 6 and not failed, (
        f"exit {done.returncode}, {len(lines) - len(failed)}/{len(lines)} ok"
        + (f"; {failed}" if failed else "")
    )


def _check_access_without_home() -> tuple[bool, str]:
    # Perintah lama di runbook (tanpa TAOS_HOME): kini harus error jelas, bukan FAIL palsu.
    done = sh([TAOS, "dashboard-check-access", "--profile", PROFILES[0]], user="taos-dash")
    text = (done.stdout + done.stderr).strip()
    return done.returncode == 1 and "TAOS_HOME" in text and "FAIL" not in text, text[-200:]


def _doctor(profile: str) -> tuple[bool, str]:
    done = taos_cli("doctor", "--profile", profile)
    privsep = re.search(r"([✓!✗]) dashboard:privsep\s+(.*)", done.stdout)
    tls = re.search(r"([✓!✗]) dashboard:tls\s+(.*)", done.stdout)
    ok = done.returncode == 0 and privsep is not None and privsep.group(1) == "✓"
    ok = ok and tls is not None and tls.group(1) != "✗"
    detail = f"exit {done.returncode}; privsep {privsep.group(0)[:90] if privsep else 'missing'}"
    return ok, detail + f"; tls {tls.group(1) if tls else 'missing'}"


def _env_unreadable(profile: str) -> tuple[bool, str]:
    done = sh(["cat", str(HOME / "profiles" / profile / ".env")], user="taos-dash")
    return done.returncode != 0 and "Permission denied" in done.stderr, done.stderr.strip()[:120]


def _sockets(profile: str) -> tuple[bool, str]:
    root = HOME / "profiles" / profile
    full = rpc(root / "rpc.sock", "status", "taos-dash")
    ui = rpc(root / "rpc-ui.sock", "ui.hello", "taos-dash")
    ui_status = rpc(root / "rpc-ui.sock", "status", "taos-dash")
    other = rpc(root / "rpc-ui.sock", "ui.hello", "admin")
    ok = full[0] == "denied" and ui[0] == "ok" and '"ok":true' in ui[1].replace(" ", "")
    ok = ok and "unknown method" in ui_status[1] and other[0] == "denied"
    return ok, (
        f"taos-dash->rpc.sock {full[0]}; taos-dash->rpc-ui.sock ui.hello {ui[0]} {ui[1][:60]};"
        f" rpc-ui.sock 'status' -> {ui_status[1][:50]}; admin->rpc-ui.sock {other[0]}"
    )


def _main_pid(unit: str) -> str:
    return sh(["systemctl", "show", "-p", "MainPID", "--value", unit]).stdout.strip()


def _sandbox() -> tuple[bool, str]:
    """Di dalam namespace mount proses dashboard: InaccessiblePaths dan ReadOnlyPaths berlaku."""
    pid = _main_pid("taos-dashboard@binance-testnet")
    if pid in {"", "0"}:
        return False, "dashboard not running"
    notes: list[str] = []
    ok = True
    for profile in PROFILES:
        for name in (".env", "rpc.sock"):
            path = HOME / "profiles" / profile / name
            done = sh(["nsenter", "-t", pid, "-m", "--", "stat", "-c", "%a %F", str(path)])
            hidden = done.stdout.strip().startswith("0 ")
            ok = ok and hidden
            notes.append(f"{profile}/{name}={'inaccessible' if hidden else done.stdout.strip()}")
    probe = HOME / "profiles" / PROFILES[0] / ".rh-write-probe"
    done = sh(["nsenter", "-t", pid, "-m", "--", "touch", str(probe)])
    readonly = done.returncode != 0 and "Read-only file system" in done.stderr
    ok = ok and readonly
    notes.append(f"root write in ns: {'EROFS' if readonly else done.stderr.strip()[:60]}")
    status = Path(f"/proc/{pid}/status").read_text()
    caps = re.search(r"CapEff:\s+(\w+)", status)
    nnp = re.search(r"NoNewPrivs:\s+(\d)", status)
    seccomp = re.search(r"Seccomp:\s+(\d)", status)
    ok = ok and caps is not None and int(caps.group(1), 16) == 0
    ok = ok and nnp is not None and nnp.group(1) == "1" and seccomp is not None
    notes.append(
        f"CapEff={caps.group(1) if caps else '?'} NoNewPrivs={nnp.group(1) if nnp else '?'}"
        f" Seccomp={seccomp.group(1) if seccomp else '?'}"
    )
    return ok, "; ".join(notes)


def _unit_identity() -> tuple[bool, str]:
    pid = _main_pid("taos-dashboard@binance-testnet")
    user = sh(["ps", "-o", "user:20=,group:20=,supgrp:60=", "-p", pid]).stdout.split()
    ok = len(user) >= 3 and user[0] == "taos-dash" and "taos-ui" in user[2]
    return ok, f"dashboard process user/group/supplementary = {' '.join(user)}"


def run() -> None:
    for profile in PROFILES:
        guarded(f"privsep: dashboard-check-access ({profile})", lambda p=profile: _check_access(p))
        guarded(
            f"privsep: taos doctor dashboard:privsep ok ({profile})", lambda p=profile: _doctor(p)
        )
        guarded(
            f"privsep: taos-dash cannot read .env ({profile})", lambda p=profile: _env_unreadable(p)
        )
        guarded(f"privsep: sockets rpc.sock/rpc-ui.sock ({profile})", lambda p=profile: _sockets(p))
    guarded("privsep: check-access without TAOS_HOME explains itself", _check_access_without_home)
    guarded("unit: dashboard runs as taos-dash + taos-ui", _unit_identity)
    guarded("unit: sandbox (InaccessiblePaths, ReadOnlyPaths, caps, NNP, seccomp)", _sandbox)
