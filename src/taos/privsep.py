"""Pemisahan hak dashboard (U3, B60): evaluasi izin, probe nyata, dan cek-diri dashboard.

Tiga pemakai:
- `taos doctor` (berjalan sebagai user daemon): evaluasi STATIS bit izin untuk user dashboard
  (`taos-dash`) dari pwd/grp — tanpa root, tanpa berpindah user.
- `taos dashboard-check-access` (dijalankan `sudo -u taos-dash ...` di Pi): percobaan NYATA
  sebagai user ini — `.env` harus EACCES, `rpc.sock` harus EACCES, journal terbaca hanya-baca,
  socket UI terjangkau.
- dashboard sendiri (`separated`): aksi tulis ditolak bila ia bisa membaca `.env` atau menulis ke
  `rpc.sock` (berjalan sebagai user daemon = belum dipisah).

ACL POSIX tidak dievaluasi (provisi tidak memakainya); root selalu dianggap bisa semuanya.
"""

import grp
import os
import pwd
import socket
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from taos.config.profile import ProfilePaths
from taos.rpc.server import SOCKET_FILE, UI_SOCKET_FILE

DASHBOARD_USER = "taos-dash"
UI_GROUP = "taos-ui"
READ, WRITE, EXEC = 4, 2, 1
_JOURNALS = ("trades.db", "state.db")
_SIDE = ("-wal", "-shm")


@dataclass(frozen=True)
class Principal:
    name: str
    uid: int
    gids: frozenset[int]


@dataclass(frozen=True)
class Finding:
    name: str
    ok: bool
    detail: str


def principal(user: str) -> Principal | None:
    try:
        entry = pwd.getpwnam(user)
    except KeyError:
        return None
    groups = {g.gr_gid for g in grp.getgrall() if user in g.gr_mem}
    return Principal(user, entry.pw_uid, frozenset({entry.pw_gid, *groups}))


type StatFn = Callable[[Path], os.stat_result]


def _bits(info: os.stat_result, who: Principal) -> int:
    mode = stat.S_IMODE(info.st_mode)
    if info.st_uid == who.uid:
        return (mode >> 6) & 7
    if info.st_gid in who.gids:
        return (mode >> 3) & 7
    return mode & 7


def may(path: Path, who: Principal, want: int, *, stat_fn: StatFn = os.stat) -> bool:
    """Apakah `who` boleh `want` pada `path` (termasuk hak masuk setiap folder induk)."""
    if who.uid == 0:
        return True
    try:
        for parent in reversed(path.parents):
            if _bits(stat_fn(parent), who) & EXEC != EXEC:
                return False
        return _bits(stat_fn(path), who) & want == want
    except OSError:
        return False


SHARED_TREES = ("skills", "logs", "pipelines")
HUB_TREE = "data"  # Data Hub: TAOS_HOME/data/market (bersama semua profil), dibaca dashboard
TREE_CAP = 2000  # per pohon: satu folder log besar tidak menahan start daemon (ExecStartPre)
type WalkFn = Callable[[Path], list[Path] | tuple[list[Path], bool]]


def walk_shared_capped(root: Path, cap: int = TREE_CAP) -> tuple[list[Path], bool]:
    """Folder dan berkas tidak tersembunyi di pohon yang dibaca dashboard, maksimum `cap` per
    pohon (dihitung per entri). Symlink tidak diikuti maupun dilaporkan. (entri, terpotong)."""
    found: list[Path] = []
    truncated = False
    tops = [root / tree for tree in SHARED_TREES]
    tops.append(root.parent.parent / HUB_TREE)  # root = TAOS_HOME/profiles/<profil>
    for top in tops:
        if top.is_symlink() or not top.is_dir():
            continue
        found.append(top)
        entries, cut = _walk_tree(top, cap)
        found.extend(entries)
        truncated = truncated or cut
    return found, truncated


def _walk_tree(top: Path, cap: int) -> tuple[list[Path], bool]:
    found: list[Path] = []
    stack = [top]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as listing:
                for entry in listing:
                    if entry.name.startswith(".") or entry.is_symlink():
                        continue
                    if len(found) >= cap:
                        return found, True
                    found.append(Path(entry.path))
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
        except OSError:
            continue
    return found, False


def walk_shared(root: Path) -> tuple[list[Path], bool]:
    return walk_shared_capped(root)


def _printable(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


def _shown(path: Path, root: Path) -> str:
    """Nama relatif terhadap profil; pohon hub (di luar profil) relatif terhadap TAOS_HOME."""
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path.relative_to(root.parent.parent))


def _tree_finding(
    root: Path, who: Principal, entries: list[Path], stat_fn: StatFn, *, truncated: bool
) -> Finding:
    """Pi 14 Nov: berkas yang ditulis ulang di folder tanpa setgid jadi bergrup user daemon dan
    dashboard gagal membacanya. Folder harus bisa dimasuki, berkas harus terbaca."""
    blocked: list[str] = []
    for path in entries:
        try:
            is_dir = stat.S_ISDIR(stat_fn(path).st_mode)
        except OSError:
            continue
        need = READ | EXEC if is_dir else READ
        if not may(path, who, need, stat_fn=stat_fn):
            blocked.append(_printable(_shown(path, root)))
    note = f" (checked the first {TREE_CAP} entries per folder)" if truncated else ""
    if not blocked:
        return Finding("shared_trees_readable", True, f"skills/logs/pipelines/data readable{note}")
    shown = ", ".join(blocked[:3]) + (f" (+{len(blocked) - 3} more)" if len(blocked) > 3 else "")
    detail = (f"not readable by the dashboard user: {shown}; shared folders need setgid 2750"
              f" group taos-ui (files 0640): run provision-dashboard-user.sh{note}")  # fmt: skip
    return Finding("shared_trees_readable", False, detail)


def _trees(root: Path, who: Principal, stat_fn: StatFn, walk_fn: WalkFn) -> Finding | None:
    """Tidak pernah melempar: doctor berjalan di ExecStartPre daemon."""
    try:
        walked = walk_fn(root)
        entries, truncated = walked if isinstance(walked, tuple) else (walked, False)
        if not entries:
            return None
        return _tree_finding(root, who, entries, stat_fn, truncated=truncated)
    except Exception as exc:  # pemeriksaan izin tidak boleh menghentikan start daemon
        return Finding("shared_trees_readable", False,
                       f"shared folders could not be checked ({type(exc).__name__})")  # fmt: skip


def static_findings(
    paths: ProfilePaths, who: Principal, *, stat_fn: StatFn = os.stat, walk_fn: WalkFn = walk_shared
) -> tuple[Finding, ...]:
    """Evaluasi bit izin untuk user dashboard (doctor). Berkas yang belum ada dilewati."""
    root = paths.root

    def exists(path: Path) -> bool:
        try:
            stat_fn(path)
        except OSError:
            return False
        return True

    journals = [root / n for n in _JOURNALS] + [root / f"{n}{s}" for n in _JOURNALS for s in _SIDE]
    present = [p for p in journals if exists(p)]
    findings = [
        Finding("env_unreadable", not may(paths.env, who, READ, stat_fn=stat_fn),
                ".env must not be readable by the dashboard user"),
        Finding("profile_not_writable", not may(root, who, WRITE, stat_fn=stat_fn),
                "the profile directory must not be writable by the dashboard user"),
        Finding("journals_read_only",
                all(may(p, who, READ, stat_fn=stat_fn) for p in present)
                and not any(may(p, who, WRITE, stat_fn=stat_fn) for p in present),
                "trades.db/state.db (+ -wal/-shm) must be readable but not writable"),
        Finding("config_readable", may(paths.config, who, READ, stat_fn=stat_fn),
                "config.yaml must be readable"),
    ]  # fmt: skip
    full, ui = root / SOCKET_FILE, root / UI_SOCKET_FILE
    if exists(full):
        blocked = not may(full, who, WRITE, stat_fn=stat_fn)
        message = "rpc.sock must not be connectable by the dashboard user"
        findings.append(Finding("rpc_sock_unreachable", blocked, message))
    if exists(ui):
        reachable = may(ui, who, WRITE, stat_fn=stat_fn)
        message = "rpc-ui.sock must be connectable by the dashboard user"
        findings.append(Finding("ui_sock_reachable", reachable, message))
    tree = _trees(root, who, stat_fn, walk_fn)
    if tree is not None:
        findings.append(tree)
    return tuple(findings)


def separated(paths: ProfilePaths) -> str | None:
    """Cek-diri dashboard: None bila terpisah, else alasan singkat (tanpa path absolut).

    `os.access` (bukan `open`): dashboard tidak pernah membuka `.env`, bahkan untuk menguji."""
    try:
        owner = paths.root.stat().st_uid
    except OSError:
        return "profile directory is not readable"
    euid = os.geteuid()
    if euid in {0, owner}:
        return "the dashboard runs as the daemon user (or root)"
    if paths.env.exists() and os.access(paths.env, os.R_OK):
        return ".env is readable by the dashboard"
    full = paths.root / SOCKET_FILE
    if full.exists() and os.access(full, os.W_OK):
        return "rpc.sock is connectable by the dashboard"
    return None


def probe(paths: ProfilePaths) -> tuple[Finding, ...]:
    """Percobaan nyata sebagai user yang menjalankan perintah ini (`sudo -u taos-dash`)."""
    from taos.dashboard.readonly import open_readonly  # noqa: PLC0415 - hanya untuk probe

    findings = [
        Finding("env_unreadable", _denied(lambda: os.close(os.open(paths.env, os.O_RDONLY))),
                "opening .env must fail with a permission error"),
        Finding("rpc_sock_unreachable", _denied(lambda: _connect(paths.root / SOCKET_FILE)),
                "connecting to rpc.sock must fail with a permission error"),
        Finding("profile_not_writable", not os.access(paths.root, os.W_OK),
                "the profile directory must not be writable"),
    ]  # fmt: skip
    for name in _JOURNALS:
        path = paths.root / name
        ok = _readable(open_readonly, path) and not os.access(path, os.W_OK)
        findings.append(
            Finding(f"{name}_read_only", ok, f"{name} must open read-only, not writable")
        )
    message = "rpc-ui.sock must accept a connection (is taos run running?)"
    findings.append(Finding("ui_sock_reachable", _reachable(paths.root / UI_SOCKET_FILE), message))
    return tuple(findings)


def _denied(action: Callable[[], object]) -> bool:
    try:
        action()
    except PermissionError:
        return True
    except OSError:
        return False
    return False


def _connect(path: Path) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(str(path))


def _reachable(path: Path) -> bool:
    try:
        _connect(path)
    except OSError:
        return False
    return True


def _readable(opener: Callable[[Path], object], path: Path) -> bool:
    try:
        conn = opener(path)
    except Exception:
        return False
    close = getattr(conn, "close", None)
    if callable(close):
        close()
    return True
