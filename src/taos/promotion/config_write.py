"""Ganti `mode:` di `config.yaml` (U5, B63) lewat penulis setelan U4a (B61).

Satu penulis untuk CLI (`taos profile promote --yes`) dan daemon (aksi web). Hanya nilai baris
`mode:` pertama yang diganti (komentar dan isi lain tetap). Teks baru divalidasi SEBELUM apa pun
ditulis; penulisan sendiri = `taos.settings.configwrite.write_config`: backup 0600 di
`.settings-backup/` (20 terakhir), tmp + fsync + `os.replace` dengan izin/grup berkas asli,
symlink ditolak. Tulisan dari web (`web=True`) juga meninggalkan penanda guard `pending.json`,
sehingga mode baru yang tidak bisa start dipulihkan otomatis oleh `taos config-recover` (unit
ExecStartPre) atau `taos run`. CLI tidak diberi penanda (edit operator tidak pernah dikembalikan).
"""

from datetime import datetime

from taos.config.loader import parse_config
from taos.config.profile import ProfilePaths
from taos.settings.configwrite import write_config
from taos.settings.files import BACKUP_DIR, KEEP, read_bytes
from taos.settings.yamltext import mode_text

__all__ = ["BACKUP_DIR", "KEEP_BACKUPS", "mode_text", "write_mode"]
KEEP_BACKUPS = KEEP["config.yaml"]


def write_mode(paths: ProfilePaths, mode: str, *, now: datetime, web: bool = False) -> str:
    """Tulis mode baru; hasil = nama berkas backup. `ConfigError` = tidak ada yang ditulis."""
    raw = read_bytes(paths.config)
    updated = mode_text(raw.decode("utf-8"), mode).encode("utf-8")
    parse_config(updated.decode("utf-8"))  # validasi dulu: gagal = config lama utuh, tanpa backup
    return write_config(paths, raw, lambda _backup: updated, now=now, web=web).backup
