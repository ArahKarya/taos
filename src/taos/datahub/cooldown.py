"""Cooldown ban: berkas `<root>/.cooldown` (ms epoch akhir cooldown) bertahan lintas run.

Setelah 418/429 (REST) atau 403/418/429 (arsip), seluruh run dihentikan dan cooldown ditulis;
run berikutnya (job atau CLI) menolak jalan sampai habis. Tanpa `Retry-After` dipakai bawaan:
429 = 5 menit, 418/403 = 1 jam. Dibatasi 3 hari. Berkas tersembunyi 0600, ditulis atomik.
"""

import contextlib
import os
import secrets
from datetime import datetime
from pathlib import Path

from taos.datahub.errors import BanError, CooldownError
from taos.datahub.names import to_ms
from taos.datahub.perms import ensure_dir

NAME = ".cooldown"
DEFAULT_429_S = 300
DEFAULT_BAN_S = 3600
MAX_S = 3 * 24 * 3600
_TOO_MANY = 429


def cooldown_seconds(error: BanError) -> int:
    default = DEFAULT_429_S if error.status == _TOO_MANY else DEFAULT_BAN_S
    return min(max(error.retry_after_s or 0, default), MAX_S)


def active_until(root: Path, now: datetime) -> int | None:
    """Akhir cooldown (ms) bila masih berlaku, selain itu None. Berkas rusak = tidak ada."""
    try:
        raw = (root / NAME).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    until = int(raw) if raw.isascii() and raw.isdigit() else 0
    return until if until > to_ms(now) else None


def check(root: Path, now: datetime) -> None:
    until = active_until(root, now)
    if until is not None:
        raise CooldownError(until)


def record(root: Path, error: BanError, now: datetime) -> int:
    """Tulis cooldown (atomik); mengembalikan akhir cooldown dalam ms."""
    until = to_ms(now) + cooldown_seconds(error) * 1000
    ensure_dir(root)
    tmp = root / f"{NAME}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(f"{until}\n")
        os.replace(tmp, root / NAME)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    return until
