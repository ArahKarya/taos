"""Ganti `mode:` di `config.yaml` secara atomik dengan backup (U5, B63).

Satu penulis untuk CLI (`taos profile promote --yes`) dan daemon (aksi web). Hanya nilai baris
`mode:` pertama yang diganti (komentar dan isi lain tetap). Teks baru divalidasi SEBELUM ditulis
(config tidak pernah setengah jadi atau tidak valid di disk), backup 0600 di
`config.backups/` (20 terakhir), lalu tmp + fsync + `os.replace` dengan izin berkas asli
(0640 di profil yang diprovisi untuk dashboard, 0600 selain itu).

Minimal dengan sengaja: bila penulis settings U4 hadir, keduanya sebaiknya disatukan.
"""

import contextlib
import os
import re
import secrets
from datetime import datetime
from pathlib import Path

from taos.config.loader import parse_config
from taos.config.profile import ProfilePaths

BACKUP_DIR = "config.backups"
KEEP_BACKUPS = 20
# Hanya nilai yang diganti; komentar di baris yang sama tetap.
_MODE_LINE = re.compile(r"^(mode:[ \t]*)[^\s#]+", re.MULTILINE)


def mode_text(original: str, mode: str) -> str:
    """Teks config dengan nilai baris `mode:` pertama diganti (atau ditambahkan di atas)."""
    if _MODE_LINE.search(original):
        return _MODE_LINE.sub(rf"\g<1>{mode}", original, count=1)
    return f"mode: {mode}\n{original}"


def write_mode(paths: ProfilePaths, mode: str, *, now: datetime) -> str:
    """Tulis mode baru; hasil = nama berkas backup. `ConfigError` = tidak ada yang ditulis."""
    raw = paths.config.read_bytes()
    updated = mode_text(raw.decode("utf-8"), mode)
    parse_config(updated)  # validasi dulu: gagal = config lama utuh
    backup = _backup(paths, raw, now)
    _atomic_write(paths.config, updated.encode("utf-8"))
    return backup.name


def _backup(paths: ProfilePaths, raw: bytes, now: datetime) -> Path:
    folder = paths.root / BACKUP_DIR
    folder.mkdir(mode=0o700, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    target = folder / f"config.yaml.{stamp}"
    suffix = 1
    while target.exists():
        suffix += 1
        target = folder / f"config.yaml.{stamp}-{suffix}"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    _prune(folder)
    return target


def _prune(folder: Path) -> None:
    found = sorted(folder.glob("config.yaml.*"), key=lambda p: p.stat().st_mtime_ns)
    for old in found[:-KEEP_BACKUPS]:
        with contextlib.suppress(OSError):
            old.unlink()


def _atomic_write(path: Path, data: bytes) -> None:
    mode = path.stat().st_mode & 0o777
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), mode)  # umask tidak boleh mengubah izin config
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    _fsync_dir(path.parent)


def _fsync_dir(folder: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
