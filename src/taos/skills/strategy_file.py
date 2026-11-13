"""Baca/tulis `skills/<nama>/SKILL.md` untuk editor web (U4b, B62), dipakai DAEMON saja.

- Symlink ditolak di tiap tingkat (`skills/`, folder, berkas): `O_NOFOLLOW` + `lstat`, tidak pernah
  `resolve()` yang mengikuti link.
- Tulis atomik dengan compare-and-swap: tmp `O_CREAT|O_EXCL|O_NOFOLLOW` di folder yang sama (izin
  mengikuti folder: 0640 di profil terprovisi), fsync, cek sha256 berkas saat ini == yang
  diharapkan, `os.replace`, fsync folder. Pemilik tetap user daemon.
"""

import contextlib
import errno
import hashlib
import os
import re
import secrets
import stat
import threading
from dataclasses import dataclass
from pathlib import Path

from taos.config.share import dir_mode, file_mode, keep_mode
from taos.skills.loader import SKILL_FILE

MAX_FILE_BYTES = 256 * 1024
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


class FileRefused(Exception):  # noqa: N818 - hasil aturan, bukan kegagalan
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class LiveFile:
    folder: Path
    raw: bytes

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.raw).hexdigest()

    @property
    def text(self) -> str:
        try:
            return self.raw.decode("utf-8")
        except UnicodeDecodeError:
            raise FileRefused("not_regular_file", "SKILL.md is not UTF-8 text") from None


def folder_of(skills: Path, name: str) -> Path:
    if not _NAME.fullmatch(name):
        raise FileRefused("unknown_strategy", f"invalid strategy name {name!r}")
    try:
        info = skills.lstat()
    except FileNotFoundError:
        raise FileRefused("unknown_strategy", "the profile has no skills folder") from None
    if stat.S_ISLNK(info.st_mode):
        raise FileRefused("symlink_refused", "a symlinked skills folder is refused")
    return skills / name


def read_live(skills: Path, name: str) -> LiveFile:
    folder = folder_of(skills, name)
    try:
        info = folder.lstat()
    except FileNotFoundError:
        raise FileRefused("unknown_strategy", f"strategy {name} does not exist") from None
    if stat.S_ISLNK(info.st_mode):
        raise FileRefused("symlink_refused", "a symlinked strategy folder is refused")
    if not stat.S_ISDIR(info.st_mode):
        raise FileRefused("not_regular_file", f"{name} is not a folder")
    raw = _read(folder / SKILL_FILE)
    if raw is None:
        raise FileRefused("unknown_strategy", f"strategy {name} has no SKILL.md")
    return LiveFile(folder, raw)


def _read(path: Path) -> bytes | None:
    """Isi berkas biasa tanpa mengikuti symlink; None = tidak ada."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise FileRefused("symlink_refused", "a symlinked SKILL.md is refused") from None
        raise
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise FileRefused("not_regular_file", "SKILL.md is not a regular file")
        if info.st_size > MAX_FILE_BYTES:
            raise FileRefused("too_large", f"SKILL.md is larger than {MAX_FILE_BYTES} bytes")
        return handle.read(MAX_FILE_BYTES + 1)


def current_sha(folder: Path) -> str | None:
    raw = _read(folder / SKILL_FILE)
    return None if raw is None else hashlib.sha256(raw).hexdigest()


def make_folder(skills: Path, name: str) -> Path:
    folder = folder_of(skills, name)
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        raise FileRefused("exists", f"{name} already exists; pick another name") from None
    folder.chmod(dir_mode(skills))
    return folder


_LOCKS: dict[Path, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def strategy_lock(skills: Path) -> threading.Lock:
    """Satu kunci per folder strategi per proses: semua tulisan status/isi (editor web, jeda/buka
    web, autopilot) memegangnya, jadi baca-ubah-tulis tidak saling menimpa (review A1 M4)."""
    key = skills.resolve()
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def write_atomic(folder: Path, data: bytes, expected_sha: str | None) -> None:
    """Ganti SKILL.md hanya bila isinya masih `expected_sha` (None = belum ada)."""
    tmp = folder / f".{SKILL_FILE}.{secrets.token_hex(6)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(tmp, flags, file_mode(folder))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if current_sha(folder) != expected_sha:
            raise FileRefused("base_changed", "the file changed while saving; reload and merge")
        os.replace(tmp, folder / SKILL_FILE)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    keep_mode(folder / SKILL_FILE, folder)
    _fsync_dir(folder)


def _fsync_dir(folder: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
