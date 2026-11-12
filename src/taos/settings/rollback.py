"""Kandidat pemulihan guard anti-brick (review U4/U5 M3, B61). Murni: tidak menulis apa pun.

Pemulihan tidak boleh lebih longgar dari berkas SEKARANG (yang gagal start) di field risiko mana
pun: dari backup terpilih, setiap field yang di berkas sekarang lebih ketat diambil dari berkas
sekarang (pengetatan diterapkan ulang), allowlist dipotong ke irisan keduanya, dan `mode` tidak
pernah naik (paper < shadow < live_micro < live). Berkas sekarang yang tidak bisa di-parse tidak
punya nilai untuk dibandingkan: backup dipakai apa adanya.
"""

from dataclasses import dataclass
from typing import Any, cast

from taos.config.loader import ConfigError, parse_config
from taos.config.schema import TaosConfig
from taos.settings.fields import FIELDS, allowlist_spec, current_value
from taos.settings.patch import classify, set_path
from taos.settings.yamltext import dump_raw, load_raw, mode_text

MODE_ORDER = ("paper", "shadow", "live_micro", "live")


@dataclass(frozen=True)
class Candidate:
    data: bytes
    backup: str
    reapplied: tuple[str, ...]  # path yang diambil dari berkas sekarang (pengetatan dijaga)


def parsed(data: bytes) -> TaosConfig | None:
    try:
        return parse_config(data.decode("utf-8"))
    except (ConfigError, UnicodeDecodeError):
        return None


def _rank(mode: str) -> int:
    return MODE_ORDER.index(mode) if mode in MODE_ORDER else len(MODE_ORDER)


def candidate(data: bytes, backup: str, current: TaosConfig | None) -> Candidate | None:
    """Backup `data` + pengetatan berkas sekarang; None bila backup itu sendiri tidak valid."""
    old = parsed(data)
    if old is None:
        return None
    if current is None:
        return Candidate(data, backup, ())
    text = data.decode("utf-8")
    raw = load_raw(text)
    reapplied = _tighten(raw, old, current)
    if reapplied:
        text = dump_raw(raw, backup)
    if _rank(current.mode) < _rank(old.mode):
        text = mode_text(text, current.mode)
        reapplied = (*reapplied, "mode")
    return Candidate(text.encode("utf-8"), backup, reapplied)


def _tighten(raw: dict[str, Any], old: TaosConfig, current: TaosConfig) -> tuple[str, ...]:
    done: list[str] = []
    for spec in FIELDS:
        was, now = current_value(old, spec), current_value(current, spec)
        if classify(spec, was, now) == "tightens":
            set_path(raw, spec.path, now)
            done.append(spec.path)
    for venue in sorted(old.risk.allowlist):
        spec = allowlist_spec(venue)
        was = cast("list[str]", current_value(old, spec))
        allowed = set(current.risk.allowlist.get(venue, ()))
        kept = [s for s in was if s in allowed]
        if kept != was:
            set_path(raw, spec.path, kept)
            done.append(spec.path)
    return tuple(done)


def diff(before: TaosConfig | None, after: TaosConfig | None) -> list[dict[str, object]]:
    """Setiap nilai efektif yang berubah (`from` = berkas gagal, `to` = hasil pemulihan)."""
    if before is None or after is None:
        return []
    old, new = _flat(before.model_dump(mode="json")), _flat(after.model_dump(mode="json"))
    return [{"path": p, "from": old.get(p), "to": new.get(p)}
            for p in sorted(old.keys() | new.keys()) if old.get(p) != new.get(p)]  # fmt: skip


def _flat(data: dict[str, Any], prefix: str = "") -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in data.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            out |= _flat(cast("dict[str, Any]", value), f"{path}.")
        else:
            out[path] = value
    return out
