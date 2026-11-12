"""Berbagi berkas baca profil dengan user dashboard (U3, B60: pemisahan hak).

Profil yang sudah diprovisikan (`deploy/provision-dashboard-user.sh`) punya folder berbit setgid
dan grup `taos-ui` dengan izin baca (2750): berkas baru di dalamnya otomatis bergrup `taos-ui`.
Daemon lalu menjaga berkas yang dibaca dashboard di 0640 (folder 2750) walaupun unit systemd
memakai `UMask=0077`. Tanpa bit setgid (instalasi satu user, test) tidak ada yang berubah:
semuanya tetap 0600/0700.

Tidak pernah disentuh: `.env`, kunci, `market.duckdb`, `rpc.sock`, `dashboard.token`, dan isi
berkas mana pun (hanya bit izin). Grup tidak pernah diberi hak tulis: SQLite membaca `-wal`/`-shm`
hanya-baca (lihat `taos.dashboard.readonly`), folder profil tidak bisa ditulis dashboard sehingga
ia tidak bisa menanam `-wal` yang diputar ulang daemon.
"""

import contextlib
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # tanpa impor saat jalan: obs.logging memakai modul ini (impor melingkar)
    from taos.config.profile import ProfilePaths

SHARED_DIR = 0o2750
SHARED_FILE = 0o640
PRIVATE_DIR = 0o700
PRIVATE_FILE = 0o600
# Berkas di akar profil yang dibaca dashboard. `-wal`/`-shm` mewarisi izin DB dari SQLite, tetapi
# yang sudah ada sebelum chmod DB (start pertama setelah provisi) ikut disamakan.
SHARED_FILES = (
    "config.yaml", "run.lock", "research_state.json",
    "trades.db", "trades.db-wal", "trades.db-shm", "state.db", "state.db-wal", "state.db-shm",
)  # fmt: skip
SHARED_TREES = ("logs", "skills", "pipelines")


def is_shared(directory: Path) -> bool:
    """Folder ini diprovisikan untuk dashboard: setgid + grup boleh membaca dan masuk."""
    try:
        mode = directory.lstat().st_mode
    except OSError:
        return False
    return stat.S_ISDIR(mode) and bool(mode & stat.S_ISGID) and mode & 0o050 == 0o050


def file_mode(directory: Path) -> int:
    """Izin untuk berkas baru di `directory`: 0640 bila dibagi, else 0600."""
    return SHARED_FILE if is_shared(directory) else PRIVATE_FILE


def dir_mode(directory: Path) -> int:
    return SHARED_DIR if is_shared(directory) else PRIVATE_DIR


def set_mode(path: Path, mode: int) -> None:
    """Izin berkas/folder milik user ini menjadi `mode` tanpa pernah gagal (symlink diabaikan).

    `taos-run@.service` memakai `RestrictSUIDSGID=yes`: chmod yang membawa bit setgid ditolak
    EPERM (juga bila bit itu sudah ada), dan chmod tanpa bit itu menghapus setgid folder. Jadi
    folder yang sudah benar tidak di-chmod sama sekali, dan bila tidak bisa ditulis ulang izinnya
    dibiarkan (provisi root yang memasang setgid; jangan sampai daemon menghapusnya).
    """
    _chmod(path, mode)


def keep_mode(path: Path, directory: Path) -> None:
    """Setelah berkas ditulis ulang (tmp + replace), izinnya mengikuti folder."""
    _chmod(path, file_mode(directory))


def share_profile(paths: "ProfilePaths") -> bool:
    """Samakan izin berkas baca profil; False (tanpa perubahan) bila profil tidak dibagi."""
    if not is_shared(paths.root):
        return False
    for name in SHARED_FILES:
        _chmod(paths.root / name, SHARED_FILE)
    for tree in SHARED_TREES:
        _share_tree(paths.root / tree)
    return True


def _share_tree(root: Path) -> None:
    if not _is_own_dir(root):
        return
    _chmod(root, SHARED_DIR)
    for current, dirs, files in os.walk(root):
        # Folder tersembunyi (mis. `skills/.backup`) tetap privat.
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        base = Path(current)
        for name in dirs:
            if _is_own_dir(base / name):
                _chmod(base / name, SHARED_DIR)
        for name in files:
            if not name.startswith("."):
                _chmod(base / name, SHARED_FILE)


def _is_own_dir(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()


def _chmod(path: Path, mode: int) -> None:
    """Hanya berkas biasa/folder milik user ini, tanpa mengikuti symlink."""
    with contextlib.suppress(OSError):
        info = path.lstat()
        if info.st_uid != os.geteuid():
            return
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            return
        if stat.S_IMODE(info.st_mode) != mode:
            # lchmod tidak ada di Linux; lstat di atas sudah memastikan ini bukan symlink.
            os.chmod(path, mode)
