"""Izin berkas pohon hub: dibaca dashboard (grup `taos-ui`), ditulis hanya daemon/CLI user `taos`.

Pohon hub dibuat saat deploy (`provision-dashboard-user.sh`): folder `data/market` berbit setgid
2750 bergrup `taos-ui`. Folder baru di bawahnya otomatis mewarisi setgid + grup; daemon TIDAK boleh
memasang setgid sendiri (`RestrictSUIDSGID`), dan chmod tanpa bit itu justru menghapusnya. Jadi
folder dibuat dengan umask 027 (hasil 0750 + setgid warisan), dan berkas dichmod 0640. Di luar
pohon yang dibagi (instalasi satu user, test) semuanya privat: folder 0700, berkas 0600.
"""

import contextlib
import os
import threading
from collections.abc import Generator
from pathlib import Path

from taos.config import share

_UMASK_LOCK = threading.Lock()  # umask berlaku se-proses: ubah di bawah lock, sebentar saja
GROUP_UMASK = 0o027
PRIVATE_UMASK = 0o077


@contextlib.contextmanager
def _umask(value: int) -> Generator[None]:
    with _UMASK_LOCK:
        previous = os.umask(value)
        try:
            yield
        finally:
            os.umask(previous)


def ensure_dir(path: Path) -> None:
    """Buat `path` beserta induk yang belum ada; tiap folder baru mengikuti induknya."""
    missing: list[Path] = []
    cursor = path
    while not cursor.exists():
        missing.append(cursor)
        if cursor.parent == cursor:
            break
        cursor = cursor.parent
    for folder in reversed(missing):
        shared = share.is_shared(folder.parent)
        with _umask(GROUP_UMASK if shared else PRIVATE_UMASK):
            folder.mkdir(exist_ok=True)


def finalize_file(path: Path) -> None:
    """Izin berkas baru mengikuti folder: 0640 bila dibagi, else 0600."""
    share.keep_mode(path, path.parent)
