"""Satu penulis `config.yaml` untuk setelan web (U4a, B61) dan promosi mode (U5, B63).

Urutan: backup isi lama ke `.settings-backup/` (0600) -> render isi baru (boleh memakai nama
backup) -> tulis atomik (izin/grup lama, symlink ditolak) -> untuk tulisan dari WEB, penanda guard
`pending.json` sehingga `taos config-recover`/`taos run` memulihkan backup bila berkas baru tidak
bisa start. Tulisan CLI tidak diberi penanda: guard tidak pernah mengembalikan edit operator di
shell.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from taos.config.profile import ProfilePaths
from taos.settings import guard
from taos.settings.files import atomic_replace, backup, file_hash


@dataclass(frozen=True)
class ConfigWrite:
    backup: str
    old_hash: str
    new_hash: str


def write_config(
    paths: ProfilePaths,
    old: bytes,
    render: Callable[[str], bytes],
    *,
    now: datetime,
    web: bool,
) -> ConfigWrite:
    """`render(nama_backup)` = isi baru yang SUDAH divalidasi pemanggil; error = tidak ditulis."""
    name = backup(paths.config, old, now)
    data = render(name)
    atomic_replace(paths.config, data)
    new_hash = file_hash(data)
    if web:
        guard.mark(paths, "config.yaml", name, new_hash)
    return ConfigWrite(name, file_hash(old), new_hash)
