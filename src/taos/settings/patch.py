"""Rencana perubahan setelan (U4a, B61): klasifikasi, diff, bagian langsung vs ditunda. Murni.

Pembanding SELALU nilai di berkas (yang akan dimuat restart), bukan nilai yang sedang ditunda.
Allowlist: penghapusan = bagian mengetatkan (langsung), penambahan = bagian melonggarkan.
"""

import copy
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, cast

from taos.config.issues import plain
from taos.config.schema import TaosConfig
from taos.settings.fields import ALLOWLIST_PREFIX, FieldSpec, current_value, spec_for

Verdict = Literal["tightens", "loosens", "neutral", "unchanged"]
Op = Literal["set", "allowlist_add"]


class PlanError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Change:
    path: str
    value: object  # bentuk JSON tervalidasi: decimal = teks, symbols = list[str]


@dataclass(frozen=True)
class Staged:
    path: str
    op: Op
    value: object  # JSON
    old: object  # JSON


@dataclass(frozen=True)
class Row:
    path: str
    label: str
    old: object
    new: object
    direction: Verdict
    applied: Literal["now", "staged", "unchanged"]
    added: tuple[str, ...] | None = None
    removed: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Plan:
    now_raw: dict[str, Any]
    full_raw: dict[str, Any]
    rows: tuple[Row, ...]
    staged: tuple[Staged, ...]
    touched: frozenset[str] = field(default_factory=frozenset[str])

    @property
    def writes(self) -> bool:
        return any(r.applied == "now" for r in self.rows)


def to_json(spec: FieldSpec, value: object) -> object:
    if isinstance(value, Decimal):
        return plain(value)
    if spec.kind == "symbols":
        return [str(v) for v in cast("Sequence[object]", value)]
    return value


def to_python(spec: FieldSpec, value: object) -> object:
    if spec.kind == "decimal":
        return Decimal(str(value))
    if spec.kind == "symbols":
        return [str(v) for v in cast("Sequence[object]", value)]
    return value


def classify(spec: FieldSpec, old: object, new: object) -> Verdict:
    if old == new:
        return "unchanged"
    if spec.direction == "neutral":
        return "neutral"
    if spec.direction == "false_loosens":
        return "loosens" if new is False else "tightens"
    if spec.direction == "true_loosens":
        return "loosens" if new is True else "tightens"
    if spec.direction == "order_loosens":
        order = spec.choices or ()
        later = order.index(str(new)) > order.index(str(old))
        return "loosens" if later else "tightens"
    higher = cast("Any", new) > cast("Any", old)
    loosens = higher if spec.direction == "higher_loosens" else not higher
    return "loosens" if loosens else "tightens"


def set_path(raw: dict[str, Any], path: str, value: object) -> None:
    """Pasang nilai di dict YAML (dict induk dibuat bila belum ada). Mutasi salinan pemanggil."""
    parts = _parts(path)
    node = raw
    for part in parts[:-1]:
        child = node.get(part)
        if child is None:
            child = {}
            node[part] = child
        if not isinstance(child, dict):
            raise PlanError("config_invalid", f"{part} in config.yaml is not a mapping")
        node = cast("dict[str, Any]", child)
    node[parts[-1]] = value


def _parts(path: str) -> list[str]:
    if path.startswith(ALLOWLIST_PREFIX):
        return ["risk", "allowlist", path.removeprefix(ALLOWLIST_PREFIX)]
    return path.split(".")


def plan(raw: dict[str, Any], config: TaosConfig, changes: Sequence[Change], *,
         delay: bool) -> Plan:  # fmt: skip
    now_raw, full_raw = copy.deepcopy(raw), copy.deepcopy(raw)
    rows: list[Row] = []
    staged: list[Staged] = []
    for change in changes:
        spec = spec_for(change.path)
        if spec is None:
            raise PlanError("not_editable", f"{change.path} is not editable from the web")
        venue = change.path.removeprefix(ALLOWLIST_PREFIX)
        if spec.kind == "symbols" and venue not in config.venues:
            raise PlanError("unknown_venue", f"{change.path}: no such venue in config.yaml")
        new = to_python(spec, change.value)
        set_path(full_raw, change.path, new)
        if spec.kind == "symbols":
            _symbols(spec, config, cast("list[str]", new), delay, (now_raw, rows, staged))
        else:
            _scalar(spec, config, new, delay, (now_raw, rows, staged))
    touched = frozenset(c.path for c in changes)
    return Plan(now_raw, full_raw, tuple(rows), tuple(staged), touched)


type _Out = tuple[dict[str, Any], list[Row], list[Staged]]


def _scalar(spec: FieldSpec, config: TaosConfig, new: object, delay: bool, out: _Out) -> None:
    now_raw, rows, staged = out
    old = current_value(config, spec)
    verdict = classify(spec, old, new)
    old_j, new_j = to_json(spec, old), to_json(spec, new)
    if verdict == "unchanged":
        rows.append(Row(spec.path, spec.label, old_j, new_j, verdict, "unchanged"))
    elif verdict == "loosens" and delay:
        rows.append(Row(spec.path, spec.label, old_j, new_j, verdict, "staged"))
        staged.append(Staged(spec.path, "set", new_j, old_j))
    else:
        set_path(now_raw, spec.path, new)
        rows.append(Row(spec.path, spec.label, old_j, new_j, verdict, "now"))


def _symbols(spec: FieldSpec, config: TaosConfig, new: list[str], delay: bool, out: _Out) -> None:
    now_raw, rows, staged = out
    old = cast("list[str]", current_value(config, spec))
    added = tuple(s for s in new if s not in old)
    removed = tuple(s for s in old if s not in new)
    if not added and not removed:
        rows.append(Row(spec.path, spec.label, old, new, "unchanged", "unchanged"))
        return
    kept = [s for s in old if s not in removed]
    if removed:
        rows.append(Row(spec.path, spec.label, old, kept, "tightens", "now", removed=removed))
    if added:
        rows.append(Row(spec.path, spec.label, old, [*kept, *added], "loosens",
                        "staged" if delay else "now", added=added))  # fmt: skip
    if added and delay:
        # `old` = isi berkas SETELAH bagian pengetatan aksi ini ditulis (dasar cek `stale`, M1).
        staged.append(Staged(spec.path, "allowlist_add", list(added), kept))
        if removed:
            set_path(now_raw, spec.path, kept)
    else:
        set_path(now_raw, spec.path, list(new))


def apply_staged(raw: dict[str, Any], items: Sequence[Staged]) -> dict[str, Any]:
    """Target ditunda di atas berkas SEKARANG (allowlist: tambah simbol yang belum ada)."""
    result = copy.deepcopy(raw)
    for item in items:
        spec = spec_for(item.path)
        if spec is None:
            raise PlanError("not_editable", f"{item.path} is no longer editable")
        if item.op == "allowlist_add":
            current = _raw_list(result, item.path)
            extra = [s for s in cast("list[str]", item.value) if s not in current]
            set_path(result, item.path, [*current, *extra])
        else:
            set_path(result, item.path, to_python(spec, item.value))
    return result


def file_value(config: TaosConfig, item: Staged) -> object:
    """Nilai path `item` di berkas sekarang (bentuk JSON), untuk audit baris `stale`."""
    spec = spec_for(item.path)
    if spec is None:
        raise PlanError("not_editable", f"{item.path} is no longer editable")
    return to_json(spec, current_value(config, spec))


def still_old(config: TaosConfig, item: Staged) -> bool:
    """Review M1: nilai berkas SEKARANG masih nilai `old` saat ditunda? Beda (operator mengubah
    path ini di luar web) = pelonggaran tidak boleh ditulis. Ejaan lain dari nilai yang sama
    (`2` vs `2.0`, urutan allowlist) tidak dihitung berubah."""
    spec = spec_for(item.path)
    if spec is None or item.old is None:
        return False
    now = current_value(config, spec)
    if spec.kind == "symbols":
        return set(cast("list[str]", now)) == {str(s) for s in cast("list[object]", item.old)}
    try:
        return now == to_python(spec, item.old)
    except ArithmeticError:
        return False


def _raw_list(raw: dict[str, Any], path: str) -> list[str]:
    node: object = raw
    for part in _parts(path):
        node = cast("dict[str, object]", node).get(part) if isinstance(node, dict) else None
    return [str(v) for v in cast("list[object]", node)] if isinstance(node, list) else []
