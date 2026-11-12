"""Edit `.env` profil per baris (U4a, B61): hanya daemon, nilai tidak pernah keluar dari sini.

Baris lain dan komentar dipertahankan; baris `NAME=` diganti, ditambah, atau dihapus. Berkas
ditulis atomik dengan izin 0600 (owner = user daemon), backup dulu.
"""

import re
from pathlib import Path

from dotenv import dotenv_values

from taos.config.secrets import KNOWN_SECRETS
from taos.settings.files import atomic_replace, backup, backup_dir, read_bytes

ENV_MODE = 0o600
_LINE_KEY = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def status(path: Path) -> dict[str, bool]:
    """Nama rahasia dikenal -> sudah di-set (tidak kosong). Hanya boolean."""
    try:
        raw = dotenv_values(path, interpolate=False) if path.exists() else {}
    except OSError:
        raw = {}
    return {name: bool(raw.get(name)) for name in KNOWN_SECRETS}


def _lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return read_bytes(path).decode("utf-8").splitlines()


def edit(path: Path, name: str, value: str | None) -> tuple[bool, str | None]:
    """Set (value) atau hapus (None) `name`. Kembali (sebelumnya di-set, nama backup)."""
    if name not in KNOWN_SECRETS:
        raise ValueError("unknown secret name")
    before = status(path).get(name, False)
    lines = _lines(path)
    kept = [line for line in lines if _key(line) != name]
    if value is None and len(kept) == len(lines):
        return before, None
    out = kept if value is None else _insert(lines, name, f"{name}='{value}'")
    old = read_bytes(path) if path.exists() else None
    name_backup = backup(path, old) if old is not None else None
    atomic_replace(path, ("\n".join(out) + "\n").encode("utf-8"), mode=ENV_MODE)
    if value is None:
        scrub(path, name)
    return before, name_backup


def scrub(path: Path, name: str) -> int:
    """Review L4: buang baris `name` dari setiap backup `.env` (rahasia yang di-unset tidak boleh
    tersisa di `.settings-backup/`). Kembali jumlah backup yang ditulis ulang."""
    folder = backup_dir(path.parent)
    changed = 0
    for item in sorted(folder.glob(f"{path.name}.*")):
        if ".tmp-" in item.name:
            continue
        lines = read_bytes(item).decode("utf-8").splitlines()
        kept = [line for line in lines if _key(line) != name]
        if len(kept) != len(lines):
            atomic_replace(item, ("\n".join(kept) + "\n").encode("utf-8"), mode=ENV_MODE)
            changed += 1
    return changed


def _insert(lines: list[str], name: str, line: str) -> list[str]:
    out: list[str] = []
    placed = False
    for current in lines:
        if _key(current) != name:
            out.append(current)
        elif not placed:
            out.append(line)
            placed = True
    return out if placed else [*out, line]


def _key(line: str) -> str | None:
    match = _LINE_KEY.match(line)
    return match.group(1) if match else None
