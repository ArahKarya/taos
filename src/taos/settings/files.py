"""Tulis berkas profil secara atomik + backup terbatas (U4a, B61). Dipakai daemon saja.

Atomik = berkas sementara di folder yang sama (`O_EXCL|O_NOFOLLOW`), izin/grup disalin dari berkas
lama, `fsync`, `os.replace`, `fsync` folder. Berkas tujuan yang berupa symlink ditolak. Backup di
`<profil>/.settings-backup/` (0700, berkas 0600; tersembunyi sehingga langkah berbagi izin dashboard
melewatinya).
"""

import contextlib
import hashlib
import os
import secrets
import stat
from datetime import UTC, datetime
from pathlib import Path

BACKUP_DIR = ".settings-backup"
# Review L4: `.env` hanya 2 versi (kunci yang dirotasi tidak menumpuk); guard tidak pernah
# memulihkan `.env` (review M3), backup-nya hanya untuk pemulihan manual operator.
KEEP = {"config.yaml": 20, ".env": 2}
_PRIVATE_DIR = 0o700
_PRIVATE_FILE = 0o600


class SettingsWriteError(Exception):
    """Berkas tidak bisa ditulis dengan aman (symlink, bukan berkas biasa, I/O)."""


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_bytes(path: Path) -> bytes:
    """Isi berkas biasa tanpa mengikuti symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise SettingsWriteError(f"cannot open {path.name}: {exc.strerror}") from None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise SettingsWriteError(f"{path.name} is not a regular file")
        return handle.read()


def atomic_replace(path: Path, data: bytes, *, mode: int | None = None) -> None:
    """Ganti `path` secara atomik; izin = `mode` atau izin berkas lama (baru: 0600)."""
    try:
        old = path.lstat()
    except FileNotFoundError:
        old = None
    if old is not None and not stat.S_ISREG(old.st_mode):
        raise SettingsWriteError(f"{path.name} is not a regular file (symlink?); refusing")
    target = mode if mode is not None else (stat.S_IMODE(old.st_mode) if old else _PRIVATE_FILE)
    tmp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(tmp, flags, _PRIVATE_FILE)
    try:
        try:
            os.fchmod(fd, target)
            if old is not None:
                with contextlib.suppress(OSError):  # grup taos-ui dipertahankan bila bisa
                    os.fchown(fd, -1, old.st_gid)
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    _fsync_dir(path.parent)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def _fsync_dir(directory: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def backup_dir(root: Path) -> Path:
    folder = root / BACKUP_DIR
    folder.mkdir(mode=_PRIVATE_DIR, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise SettingsWriteError(f"{BACKUP_DIR} is not a directory")
    if stat.S_IMODE(info.st_mode) != _PRIVATE_DIR:
        folder.chmod(_PRIVATE_DIR)
    return folder


def stamp(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%S%fZ")


def backup(path: Path, data: bytes, now: datetime | None = None) -> str:
    """Salinan 0600 dari isi lama; mengembalikan nama berkas backup. Backup lama dipangkas."""
    folder = backup_dir(path.parent)
    base = f"{path.name}.{stamp(now)}"
    name, n = base, 1
    while (folder / name).exists():  # dua tulis di mikrodetik yang sama: jangan menimpa
        name, n = f"{base}-{n}", n + 1
    atomic_replace(folder / name, data, mode=_PRIVATE_FILE)
    _prune(folder, path.name)
    return name


def _prune(folder: Path, base: str) -> None:
    keep = KEEP.get(base, 10)
    found = sorted(p.name for p in folder.iterdir() if p.name.startswith(f"{base}.")
                   and ".tmp-" not in p.name)  # fmt: skip
    for name in found[:-keep]:
        with contextlib.suppress(OSError):
            (folder / name).unlink()


def restore(path: Path, name: str, *, mode: int | None = None) -> bytes:
    """Kembalikan backup `name` ke `path` (atomik; izin = `mode` atau izin berkas sekarang)."""
    if "/" in name or not name.startswith(f"{path.name}."):
        raise SettingsWriteError("backup name does not belong to this file")
    data = read_bytes(backup_dir(path.parent) / name)
    atomic_replace(path, data, mode=mode)
    return data
