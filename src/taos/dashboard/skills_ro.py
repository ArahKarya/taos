"""Pemuat strategi jalur baca dashboard (review U2 L3/L4): parser yang sama dengan daemon
(`skills.loader.parse_strategy`), tetapi lebih ketat terhadap berkas yang dibaca.

- `SKILL.md` atau folder strategi berupa symlink ditolak (dashboard tidak mengikuti link ke luar
  folder `skills/`); berkas lebih besar dari `MAX_SKILL_BYTES` ditolak tanpa dibaca utuh.
- Pesan error YAML hanya menyisakan posisi (baris/kolom): cuplikan isi berkas yang biasanya
  disertakan parser YAML tidak dikirim ke browser.
"""

import re
import stat
from pathlib import Path

from taos.skills.loader import SKILL_FILE, LoadReport, Strategy, StrategyError, parse_strategy

MAX_SKILL_BYTES = 256 * 1024
_POSITION = re.compile(r"line (\d+), column (\d+)")


def describe(message: str) -> str:
    """Error YAML -> `invalid YAML at line L, column C`; error skema dibiarkan."""
    if "invalid YAML" not in message and "YAML" not in message:
        return message
    found = _POSITION.findall(message)
    if not found:
        return "invalid YAML"
    line, column = found[-1]
    return f"invalid YAML at line {line}, column {column}"


def _read(path: Path) -> str:
    for part in (path.parent, path):
        if part.is_symlink():
            raise StrategyError("symlinked SKILL.md or folder is refused by the dashboard")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise StrategyError("SKILL.md is not a regular file")
    if info.st_size > MAX_SKILL_BYTES:
        raise StrategyError(f"SKILL.md is too large for the dashboard (> {MAX_SKILL_BYTES} bytes)")
    with path.open("rb") as handle:
        raw = handle.read(MAX_SKILL_BYTES + 1)
    if len(raw) > MAX_SKILL_BYTES:
        raise StrategyError(f"SKILL.md is too large for the dashboard (> {MAX_SKILL_BYTES} bytes)")
    return raw.decode("utf-8")


def load_strategies(skills_dir: Path) -> LoadReport:
    if not skills_dir.is_dir() or skills_dir.is_symlink():
        return LoadReport((), ())
    strategies: list[Strategy] = []
    errors: list[tuple[Path, str]] = []
    for path in sorted(skills_dir.glob(f"*/{SKILL_FILE}")):
        try:
            strategies.append(parse_strategy(_read(path), path))
        except (StrategyError, OSError, UnicodeDecodeError) as exc:
            errors.append((path, describe(str(exc))))
    return LoadReport(tuple(strategies), tuple(errors))
