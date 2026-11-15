"""U3 (B60): evaluasi pemisahan hak dashboard (statis untuk doctor, probe nyata, cek-diri).

Yang hanya bisa dibuktikan di Pi (dua user unix sungguhan): `sudo -u taos-dash taos
dashboard-check-access`. Di sini: evaluasi bit izin dengan tabel stat palsu (user lain tanpa
root), dan probe nyata dengan bit pemilik (proses test = pemilik, izin dicabut lewat chmod).
"""

import os
import shutil
import socket
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from taos.config.profile import ProfilePaths
from taos.doctor_dashboard import privsep_check
from taos.privsep import (
    READ,
    WRITE,
    Finding,
    Principal,
    may,
    probe,
    separated,
    static_findings,
)

DAEMON, DASH, UI = 1000, 1001, 2000
DASH_USER = Principal("taos-dash", DASH, frozenset({DASH, UI}))
ROOT = Path("/srv/taos/p")


def _st(mode: int, uid: int = DAEMON, gid: int = UI, kind: int = stat.S_IFREG) -> os.stat_result:
    return os.stat_result((kind | mode, 0, 0, 1, uid, gid, 0, 0, 0, 0))


def _dir(mode: int, uid: int = DAEMON, gid: int = UI) -> os.stat_result:
    return _st(mode, uid, gid, stat.S_IFDIR)


def _table() -> dict[Path, os.stat_result]:
    return {
        Path("/"): _dir(0o755, 0, 0), Path("/srv"): _dir(0o755, 0, 0),
        Path("/srv/taos"): _dir(0o750), ROOT: _dir(0o2750),
        ROOT / ".env": _st(0o600), ROOT / "config.yaml": _st(0o640),
        ROOT / "trades.db": _st(0o640), ROOT / "trades.db-wal": _st(0o640),
        ROOT / "trades.db-shm": _st(0o640), ROOT / "state.db": _st(0o640),
        ROOT / "rpc.sock": _st(0o600, kind=stat.S_IFSOCK),
        ROOT / "rpc-ui.sock": _st(0o660, kind=stat.S_IFSOCK),
    }  # fmt: skip


def _stat_fn(table: dict[Path, os.stat_result]):
    def fake(path: Path) -> os.stat_result:
        if path not in table:
            raise FileNotFoundError(path)
        return table[path]

    return fake


def _findings(table: dict[Path, os.stat_result]) -> dict[str, bool]:
    paths = ProfilePaths(name="p", root=ROOT)
    return {f.name: f.ok for f in static_findings(paths, DASH_USER, stat_fn=_stat_fn(table))}


def test_provisioned_layout_passes_every_check() -> None:
    assert _findings(_table()) == {
        "env_unreadable": True, "profile_not_writable": True, "journals_read_only": True,
        "config_readable": True, "rpc_sock_unreachable": True, "ui_sock_reachable": True,
    }  # fmt: skip


@pytest.mark.parametrize(
    ("override", "broken"),
    [
        ({".env": _st(0o640)}, "env_unreadable"),
        ({"rpc__sock": _st(0o660, kind=stat.S_IFSOCK)}, "rpc_sock_unreachable"),
        ({"trades__db-shm": _st(0o660)}, "journals_read_only"),
        ({"state__db": _st(0o600)}, "journals_read_only"),
        ({"rpc-ui__sock": _st(0o600, kind=stat.S_IFSOCK)}, "ui_sock_reachable"),
    ],
)
def test_sabotaged_modes_are_detected(override: dict[str, os.stat_result], broken: str) -> None:
    # Kunci tabel memakai `__` untuk titik agar bisa jadi nama argumen.
    table = _table()
    for key, value in override.items():
        table[ROOT / key.replace("__", ".")] = value

    found = _findings(table)

    assert found[broken] is False
    assert sum(not ok for ok in found.values()) == 1


def test_group_writable_profile_dir_is_detected() -> None:
    table = _table()
    table[ROOT] = _dir(0o2770)

    assert _findings(table)["profile_not_writable"] is False


def test_traversal_is_required() -> None:
    table = _table()
    table[Path("/srv/taos")] = _dir(0o700)

    assert not may(ROOT / "config.yaml", DASH_USER, READ, stat_fn=_stat_fn(table))
    assert not may(ROOT / ".env", DASH_USER, READ, stat_fn=_stat_fn(table))


def test_root_can_do_anything() -> None:
    assert may(ROOT / ".env", Principal("root", 0, frozenset()), WRITE, stat_fn=_stat_fn(_table()))


def test_doctor_warns_when_user_missing_or_layout_wrong(tmp_path: Path) -> None:
    paths = ProfilePaths(name="p", root=tmp_path)
    (tmp_path / ".env").write_text("X=1")
    (tmp_path / ".env").chmod(0o644)
    me = Principal("me-as-other", os.geteuid() + 12345, frozenset({os.getgid()}))

    missing = privsep_check(paths, None)
    wrong = privsep_check(paths, me)

    assert missing.status == "warn"
    assert "provision-dashboard-user.sh" in (missing.fix or "")
    assert wrong.status == "warn"


# --- probe nyata dan cek-diri -------------------------------------------------------------


@pytest.fixture
def profile() -> Iterator[ProfilePaths]:
    root = Path(tempfile.mkdtemp(prefix="t", dir="/tmp"))
    (root / ".env").write_text("SECRET=x")
    yield ProfilePaths(name="p", root=root)
    for entry in root.iterdir():
        entry.chmod(0o700)
    shutil.rmtree(root, ignore_errors=True)


def _listen(path: Path) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.listen(16)
    return sock


@pytest.mark.skipif(os.geteuid() == 0, reason="root mengabaikan bit izin")
def test_probe_reports_real_denials(profile: ProfilePaths) -> None:
    full = _listen(profile.root / "rpc.sock")
    ui = _listen(profile.root / "rpc-ui.sock")
    try:
        same_user = {f.name: f.ok for f in probe(profile)}
        (profile.root / ".env").chmod(0o000)
        (profile.root / "rpc.sock").chmod(0o000)
        denied = {f.name: f.ok for f in probe(profile)}
    finally:
        full.close()
        ui.close()

    # Sabotase: user yang sama dengan daemon bisa membaca .env dan menyambung ke rpc.sock.
    assert same_user["env_unreadable"] is False
    assert same_user["rpc_sock_unreachable"] is False
    assert denied["env_unreadable"] is True
    assert denied["rpc_sock_unreachable"] is True
    assert denied["ui_sock_reachable"] is True


def test_dashboard_self_check_refuses_same_user(profile: ProfilePaths) -> None:
    reason = separated(profile)

    assert reason is not None
    assert "daemon user" in reason


SKILL_DIR, SKILL = ROOT / "skills" / "breakout", ROOT / "skills" / "breakout" / "SKILL.md"


def _with_skill(skill_file: os.stat_result) -> dict[Path, os.stat_result]:
    table = _table()
    table[ROOT / "skills"] = _dir(0o2750)
    table[SKILL_DIR] = _dir(0o750)
    table[SKILL] = skill_file
    return table


def _tree_findings(table: dict[Path, os.stat_result]) -> dict[str, Finding]:
    paths = ProfilePaths(name="p", root=ROOT)
    found = static_findings(paths, DASH_USER, stat_fn=_stat_fn(table),
                            walk_fn=lambda _root: [ROOT / "skills", SKILL_DIR, SKILL])  # fmt: skip
    return {f.name: f for f in found}


def test_a_skill_file_in_the_wrong_group_is_detected() -> None:
    """Pi 14 Nov: SKILL.md ditulis ulang di folder tanpa setgid jadi bergrup `taos`; layar
    Strategi dashboard "Permission denied"."""
    wrong = _tree_findings(_with_skill(_st(0o640, gid=DAEMON)))["shared_trees_readable"]
    right = _tree_findings(_with_skill(_st(0o640)))["shared_trees_readable"]

    assert wrong.ok is False
    assert "skills/breakout/SKILL.md" in wrong.detail
    assert right.ok is True


def test_without_shared_trees_there_is_no_tree_finding() -> None:
    paths = ProfilePaths(name="p", root=ROOT)
    found = static_findings(paths, DASH_USER, stat_fn=_stat_fn(_table()), walk_fn=lambda _r: [])

    assert "shared_trees_readable" not in {f.name for f in found}


def test_walk_is_capped_per_tree_skips_symlinks_and_never_raises(tmp_path: Path) -> None:
    """Review M/L: satu folder besar tidak menahan start daemon, pohon lain tetap diperiksa,
    symlink tidak diikuti, dan error saat menelusuri tidak pernah menggagalkan doctor."""
    from taos import privsep  # noqa: PLC0415

    logs, skills = tmp_path / "logs", tmp_path / "skills"
    logs.mkdir()
    skills.mkdir()
    for i in range(30):
        (logs / f"f{i}.log").write_text("x")
    (skills / "SKILL.md").write_text("x")
    (skills / "link.md").symlink_to(tmp_path / "outside")

    found, truncated = privsep.walk_shared_capped(tmp_path, cap=10)

    assert truncated is True
    assert skills / "SKILL.md" in found
    assert skills / "link.md" not in found
    assert sum(1 for p in found if p.parent == logs) <= 10

    def boom(_root: Path) -> list[Path]:
        raise ValueError("odd name")

    paths = ProfilePaths(name="p", root=ROOT)
    names = {f.name: f for f in static_findings(paths, DASH_USER, stat_fn=_stat_fn(_table()),
                                                walk_fn=boom)}  # fmt: skip
    assert names["shared_trees_readable"].ok is False
    assert "could not be checked" in names["shared_trees_readable"].detail


def test_reported_names_are_escaped() -> None:
    table = _with_skill(_st(0o640, gid=DAEMON))
    bad = SKILL_DIR / "evil\nline.md"
    table[bad] = _st(0o640, gid=DAEMON)
    paths = ProfilePaths(name="p", root=ROOT)
    found = static_findings(paths, DASH_USER, stat_fn=_stat_fn(table), walk_fn=lambda _r: [bad])

    detail = {f.name: f for f in found}["shared_trees_readable"].detail
    assert "\n" not in detail


# Data Hub: pohon TAOS_HOME/data (bersama semua profil) ikut diperiksa doctor.
HUB_DIR = ROOT.parent.parent / "data" / "market" / "binance" / "BTC-USDT" / "1h"
HUB_FILE = HUB_DIR / "2024-01.parquet"


def _hub_findings(file_stat: os.stat_result) -> dict[str, Finding]:
    table = _table()
    table[Path("/srv/data")] = _dir(0o2750)
    for folder in (HUB_DIR, *HUB_DIR.parents):
        if folder.is_relative_to(Path("/srv/data")):
            table[folder] = _dir(0o2750)
    table[HUB_FILE] = file_stat
    paths = ProfilePaths(name="p", root=ROOT)
    found = static_findings(
        paths, DASH_USER, stat_fn=_stat_fn(table), walk_fn=lambda _root: [HUB_DIR, HUB_FILE]
    )
    return {f.name: f for f in found}


def test_hub_file_in_the_wrong_group_is_reported_with_a_home_relative_name() -> None:
    wrong = _hub_findings(_st(0o640, gid=DAEMON))["shared_trees_readable"]
    right = _hub_findings(_st(0o640))["shared_trees_readable"]

    assert wrong.ok is False
    assert "data/market/binance/BTC-USDT/1h/2024-01.parquet" in wrong.detail
    assert right.ok is True
    assert "data" in right.detail


def test_hub_file_without_group_read_is_reported() -> None:
    assert _hub_findings(_st(0o600))["shared_trees_readable"].ok is False


def test_real_walk_includes_the_hub_tree_next_to_the_profiles(tmp_path: Path) -> None:
    from taos import privsep  # noqa: PLC0415

    profile = tmp_path / "profiles" / "p"
    (profile / "logs").mkdir(parents=True)
    hub = tmp_path / "data" / "market" / "binance" / "BTC-USDT" / "1h"
    hub.mkdir(parents=True)
    (hub / "2024-01.parquet").write_bytes(b"x")
    (hub / ".hidden.tmp").write_bytes(b"x")  # berkas tersembunyi: tidak dibagi

    found, _ = privsep.walk_shared_capped(profile)

    assert hub / "2024-01.parquet" in found
    assert hub / ".hidden.tmp" not in found
    assert tmp_path / "data" in found
