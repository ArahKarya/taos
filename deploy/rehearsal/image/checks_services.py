"""Cek layanan systemd: tetap hidup, restart, izin berkas bersama, rotasi log, WAL/immutable."""

import grp
import pwd
import stat
import time
from pathlib import Path

from rh_common import HOME, OPERATOR, PROFILES, PY, data, guarded, http, sh, wait_for

DASHBOARD = "taos-dashboard@binance-testnet"
UNITS = (*(f"taos-run@{p}" for p in PROFILES), DASHBOARD)
SHARED = (
    "config.yaml",
    "trades.db",
    "state.db",
    "logs/taos.log",
    "logs/errors.log",
    "logs/trades.log",
)


def _show(unit: str, prop: str) -> str:
    return sh(["systemctl", "show", "-p", prop, "--value", unit]).stdout.strip()


def _tracebacks(unit: str, since: str) -> int:
    log = sh(["journalctl", "-u", unit, "--since", since, "-o", "cat", "--no-pager"]).stdout
    return log.count("Traceback")


def _file_tracebacks() -> dict[str, int]:
    found: dict[str, int] = {}
    for profile in PROFILES:
        for path in (HOME / "profiles" / profile / "logs").glob("*.log*"):
            count = path.read_text(errors="replace").count("Traceback")
            if count:
                found[str(path)] = count
    return found


def _stable(seconds: int) -> tuple[bool, str]:
    since = time.strftime("%Y-%m-%d %H:%M:%S")
    restarts = {u: _show(u, "NRestarts") for u in UNITS}
    time.sleep(seconds)
    notes, ok = [], True
    for unit in UNITS:
        active = _show(unit, "ActiveState") == "active"
        same = _show(unit, "NRestarts") == restarts[unit]
        tb = _tracebacks(unit, since)
        ok = ok and active and same and tb == 0
        notes.append(f"{unit} active={active} restarts+0={same} tracebacks={tb}")
    files = _file_tracebacks()
    return ok and not files, "; ".join(notes) + f"; tracebacks in logs/*.log: {files or 0}"


def _restart(unit: str) -> tuple[bool, str]:
    since = time.strftime("%Y-%m-%d %H:%M:%S")
    before = _show(unit, "MainPID")
    sh(["systemctl", "restart", unit], timeout=120)
    up = wait_for(
        lambda: _show(unit, "ActiveState") == "active" and _show(unit, "SubState") == "running", 90
    )
    after = _show(unit, "MainPID")
    if unit.startswith("taos-run@"):
        root = HOME / "profiles" / unit.split("@", 1)[1]
        up = up and wait_for((root / "rpc-ui.sock").is_socket, 60)
    else:
        up = up and wait_for(
            lambda: http(OPERATOR, "GET", "/api/v1/session").get("status") == 200, 60
        )
    time.sleep(5)
    tb = _tracebacks(unit, since)
    still = _show(unit, "ActiveState") == "active"
    return up and still and before != after and tb == 0, (
        f"pid {before} -> {after}, active={still}, tracebacks={tb}"
    )


def _mode(path: Path) -> tuple[int, str, str]:
    info = path.lstat()
    return (
        stat.S_IMODE(info.st_mode),
        pwd.getpwuid(info.st_uid).pw_name,
        grp.getgrgid(info.st_gid).gr_name,
    )


def _mode_or_none(path: Path) -> tuple[int, str, str] | None:
    """Mode berkas, atau None bila tidak ada: laporan cek tetap memuat penyebab sebenarnya."""
    try:
        return _mode(path)
    except OSError:
        return None


def _modes(profile: str) -> tuple[bool, str]:
    root = HOME / "profiles" / profile
    want = dict.fromkeys(SHARED, (416, "taos", "taos-ui"))
    want |= {
        "logs": (0o2750, "taos", "taos-ui"),
        ".": (0o2750, "taos", "taos-ui"),
        ".env": (0o600, "taos", "taos"),
        "rpc-ui.sock": (0o660, "taos", "taos-ui"),
    }
    bad = []
    for name, expected in want.items():
        got = _mode(root / name)
        if got != expected:
            bad.append(f"{name}={oct(got[0])} {got[1]}:{got[2]} (want {oct(expected[0])})")
    # rpc.sock: grupnya ikut folder setgid (taos-ui), yang menentukan adalah 0600 milik taos.
    sock = _mode(root / "rpc.sock")
    if sock[:2] != (0o600, "taos"):
        bad.append(f"rpc.sock={oct(sock[0])} {sock[1]}:{sock[2]} (want 0o600 taos)")
    for extra in ("trades.db-wal", "trades.db-shm", "state.db-wal", "state.db-shm"):
        path = root / extra
        if path.exists() and _mode(path)[0] & 0o022:
            bad.append(f"{extra} group/other-writable")
    return (
        not bad,
        "shared files 0640 taos:taos-ui, dirs 2750, rpc-ui.sock 0660, .env/rpc.sock 0600"
        if not bad
        else "; ".join(bad),
    )


ROTATE = """
import logging, sys
from pathlib import Path
from taos.obs.logging import configure_logging, shutdown_logging
configure_logging(Path(sys.argv[1]), max_bytes=4096, backup_count=3)
for i in range(400):
    logging.getLogger("taos.rehearsal").info("rotation line %s %s", i, "x" * 60)
shutdown_logging()
"""


def _rotation() -> tuple[bool, str]:
    """Rotasi log dengan hardening yang sama dengan taos-run@ (User, UMask, RestrictSUIDSGID,
    ProtectSystem...), di folder bersama 2750 milik taos (bukan log profil yang sedang dipakai)."""
    probe = HOME / "profiles" / ".rotation-probe"
    sh(["rm", "-rf", str(probe)])
    sh(
        [
            "install",
            "-d",
            "-o",
            "taos",
            "-g",
            "taos-ui",
            "-m",
            "2750",
            str(probe),
            str(probe / "logs"),
        ]
    )
    script = Path("/tmp/rh-rotate.py")  # noqa: S108 - container gladi, root
    script.write_text(ROTATE)
    script.chmod(0o644)
    props = [
        "User=taos",
        "Group=taos",
        "UMask=0077",
        "RestrictSUIDSGID=yes",
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "ReadWritePaths=/var/lib/taos",
        "PrivateTmp=no",
        "ProtectHome=yes",
        "LockPersonality=yes",
    ]
    cmd = [
        "systemd-run",
        "--wait",
        "--pipe",
        "-q",
        *[f"-p{p}" for p in props],
        "-E",
        "TAOS_HOME=/var/lib/taos",
        PY,
        str(script),
        str(probe / "logs"),
    ]
    done = sh(cmd, timeout=120)
    files = sorted((probe / "logs").glob("taos.log*"))
    modes = {f.name: _mode(f) for f in files}
    readable = sh(["head", "-c", "1", str(probe / "logs" / "taos.log.1")], user="taos-dash")
    ok = done.returncode == 0 and len(files) >= 3 and readable.returncode == 0
    ok = ok and all(m == (0o640, "taos", "taos-ui") for m in modes.values())
    ok = ok and _mode(probe / "logs") == (0o2750, "taos", "taos-ui")
    sh(["rm", "-rf", str(probe)])
    shown = {k: f"{oct(v[0])} {v[2]}" for k, v in modes.items()}
    return (
        ok,
        f"exit {done.returncode} {done.stderr.strip()[-120:]}; {shown}; taos-dash reads .1:"
        f" {readable.returncode == 0}",
    )


HUB_WRITE = """
from decimal import Decimal as D
from taos.datahub.names import Month, hub_root
from taos.datahub.rows import Row
from taos.datahub.store import HubStore
rows = [Row(1704067200000 + i * 3600000, D(1), D(2), D(1), D(2), D(3)) for i in range(5)]
HubStore(hub_root()).write_month("binance", "ZZZ/USDT", "1h", Month(2024, 1), rows, seal=None)
"""
HUB_READ = """
from taos.datahub.coverage import scan_coverage
from taos.datahub.names import hub_root
print(sum(s.candles for s in scan_coverage(hub_root())))
"""


def _hub_tree() -> tuple[bool, str]:
    """Data Hub: penulis di bawah hardening taos-run@ (UMask 0077, RestrictSUIDSGID) menghasilkan
    folder 2750 + berkas 0640 bergrup taos-ui di bawah induk setgid hasil provisi; taos-dash
    (bukan pemilik) membacanya lewat DuckDB dan lewat API dashboard."""
    base = HOME / "data" / "market"
    props = ["User=taos", "Group=taos", "UMask=0077", "RestrictSUIDSGID=yes",
             "NoNewPrivileges=yes", "ProtectSystem=strict", "ReadWritePaths=/var/lib/taos",
             "PrivateTmp=yes", "ProtectHome=yes", "LockPersonality=yes"]  # fmt: skip
    cmd = ["systemd-run", "--wait", "--pipe", "-q", *[f"-p{p}" for p in props],
           "-E", "TAOS_HOME=/var/lib/taos", PY, "-c", HUB_WRITE]  # fmt: skip
    done = sh(cmd, timeout=120)
    series = base / "binance" / "ZZZ-USDT" / "1h"
    file = series / "2024-01.parquet"
    folders = {p.name: _mode_or_none(p) for p in (base, base / "binance", series.parent, series)}
    read = sh([PY, "-c", HUB_READ], user="taos-dash", env={"TAOS_HOME": "/var/lib/taos"})
    api = data(http(OPERATOR, "GET", f"/api/v1/profiles/{PROFILES[0]}/data/coverage"))
    listed = [s for s in api.get("series", []) if s.get("symbol") == "ZZZ/USDT"]
    file_mode = _mode_or_none(file)
    ok = done.returncode == 0 and file_mode == (0o640, "taos", "taos-ui")
    ok = ok and all(m == (0o2750, "taos", "taos-ui") for m in folders.values())
    ok = ok and read.stdout.strip() == "5" and bool(listed) and listed[0].get("candles") == 5
    sh(["rm", "-rf", str(base / "binance")])
    return ok, (
        f"writer exit {done.returncode} {done.stderr.strip()[-160:]}; file {file_mode};"
        f" dirs {sorted({oct(m[0]) if m else 'missing' for m in folders.values()})};"
        f" taos-dash reads "
        f"{read.stdout.strip() or read.stderr.strip()[-80:]}; api rows {len(listed)}"
    )


def _wal_live(profile: str) -> tuple[bool, str]:
    root = HOME / "profiles" / profile
    wal = (root / "state.db-wal").exists()
    audit = http(OPERATOR, "GET", f"/api/v1/profiles/{profile}/audit?kind=web_action&limit=5")
    items = (audit.get("json") or {}).get("data") or []  # type: ignore[union-attr]
    return wal and audit.get("status") == 200 and bool(items), (
        f"state.db-wal present={wal}; audit rows read while daemon writes: {len(items)}"
    )


def _immutable(profile: str) -> tuple[bool, str]:
    unit = f"taos-run@{profile}"
    root = HOME / "profiles" / profile
    sh(["systemctl", "stop", unit], timeout=120)
    try:
        leftovers = [p.name for p in root.glob("*.db-wal")]
        overview = http(OPERATOR, "GET", f"/api/v1/profiles/{profile}/overview")
        audit = http(OPERATOR, "GET", f"/api/v1/profiles/{profile}/audit?kind=web_action&limit=5")
        items = (audit.get("json") or {}).get("data") or []  # type: ignore[union-attr]
        actions = data(http(OPERATOR, "GET", f"/api/v1/profiles/{profile}/actions"))
    finally:
        sh(["systemctl", "start", unit], timeout=120)
        wait_for((root / "rpc-ui.sock").is_socket, 90)
    ok = not leftovers and overview.get("status") == 200 and audit.get("status") == 200
    ok = ok and bool(items) and actions.get("reason") in {"daemon_down", "daemon_no_ui_socket"}
    return ok, (
        f"-wal after stop: {leftovers or 'none'}; overview {overview.get('status')};"
        f" audit rows {len(items)}; actions.reason {actions.get('reason')}"
    )


def stability(seconds: int) -> None:
    guarded(
        f"services: daemons + dashboard stay up {seconds} s, no tracebacks",
        lambda: _stable(seconds),
    )


def restarts() -> None:
    for unit in UNITS:
        guarded(f"services: restart {unit} comes back", lambda u=unit: _restart(u))
    for profile in PROFILES:
        guarded(f"files: modes after daemon restart ({profile})", lambda p=profile: _modes(p))


def files() -> None:
    guarded("files: log rotation under taos-run hardening keeps 0640 taos-ui", _rotation)
    guarded("files: data hub tree 2750/0640 taos-ui, readable by taos-dash and the API", _hub_tree)
    for profile in PROFILES:
        guarded(
            f"wal: dashboard reads while daemon writes ({profile})", lambda p=profile: _wal_live(p)
        )
    guarded(
        f"wal: immutable fallback with daemon stopped ({PROFILES[1]})",
        lambda: _immutable(PROFILES[1]),
    )
