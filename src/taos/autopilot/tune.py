"""Aksi `tune` (A1 §3): jalur parameter yang boleh disetel, batasnya, dan teks SKILL.md baru.

Hanya angka di `signals.<i>.<field>`, `stop.period`, `stop.mult`, `stop.pct`, `sizing.pct`.
`sizing.pct`, `stop.mult`, `stop.pct` tidak boleh naik (ukuran/risiko per unit tidak bertambah).
Setiap nilai berubah paling banyak ±50% dari nilai sekarang. Teks baru = frontmatter yang ditulis
ulang (komentar frontmatter hilang, angka persis) + playbook persis seperti semula; hasilnya
divalidasi ulang skema strategi dan, saat disimpan, oleh editor U4b.
"""

import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, cast

import yaml

from taos.config.loader import ConfigError, exact_yaml
from taos.skills.schema import StrategySpec

MAX_PATHS = 4
MAX_CHANGE = Decimal("0.5")
_SIGNAL = re.compile(r"^signals\.([0-4])\.([a-z_]{1,32})$")
_FIXED = frozenset({"stop.period", "stop.mult", "stop.pct", "sizing.pct"})
NO_INCREASE = frozenset({"sizing.pct", "stop.mult", "stop.pct"})
# Teks/enum di dalam sinyal (bukan angka) dan field strategi yang tidak pernah disetel autopilot.
_SIGNAL_TEXT = frozenset({"type", "role", "sources", "topic"})
FORBIDDEN = frozenset({
    "leverage", "sides", "symbols", "venues", "risk_overrides", "decision_mode", "schedule",
    "timeframe", "status", "name", "created_by", "pinned", "version", "description",
})  # fmt: skip
_FENCE = "---"


class TuneError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _number(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        return None
    return Decimal(value)


def _current(data: Mapping[str, Any], path: str) -> object:
    node: object = data
    for part in path.split("."):
        if isinstance(node, Mapping):
            node = cast("Mapping[str, object]", node).get(part)
        elif isinstance(node, (list, tuple)) and part.isdigit():
            items = cast("list[object]", node)
            node = items[int(part)] if int(part) < len(items) else None
        else:
            return None
    return node


def check_path(path: str) -> None:
    head = path.split(".", 1)[0]
    if head in FORBIDDEN:
        raise TuneError("forbidden_field", f"{path} is never tuned by the autopilot")
    signal = _SIGNAL.match(path)
    if signal is not None and signal.group(2) not in _SIGNAL_TEXT:
        return
    if path not in _FIXED:
        raise TuneError("forbidden_field", f"{path} is not a tunable number")


def check_change(spec: StrategySpec, path: str, value: object) -> Decimal | int:
    """Nilai baru yang sah untuk `path` (int bila field-nya int), atau TuneError."""
    check_path(path)
    old = _current(spec.model_dump(mode="python"), path)
    old_n, new_n = _number(old), _number(value)
    if old_n is None:
        raise TuneError("unknown_path", f"{path} is not a number in this strategy")
    if new_n is None:
        raise TuneError("not_numeric", f"{path}: the new value must be a number")
    if path in NO_INCREASE and new_n > old_n:
        code = "sizing_up" if path.startswith("sizing") else "stop_up"
        raise TuneError(code, f"{path} may not increase ({old_n} -> {new_n})")
    if new_n == old_n:
        raise TuneError("no_change", f"{path} already is {old_n}")
    if abs(new_n - old_n) > abs(old_n) * MAX_CHANGE:
        raise TuneError("change_too_large", f"{path}: {old_n} -> {new_n} is more than ±50%")
    if isinstance(old, int):
        if new_n != new_n.to_integral_value():
            raise TuneError("not_numeric", f"{path} must be a whole number")
        return int(new_n)
    return new_n


def _split(text: str) -> tuple[str, str]:
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != _FENCE:
        raise TuneError("invalid_spec", "SKILL.md has no frontmatter")
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == _FENCE), None)
    if end is None:
        raise TuneError("invalid_spec", "frontmatter is not closed")
    return "\n".join(lines[1:end]), "\n".join(lines[end + 1 :])


class _Dumper(yaml.SafeDumper):
    pass


def _decimal(dumper: yaml.SafeDumper, value: Decimal) -> yaml.ScalarNode:
    text = format(value, "f")
    tag = "tag:yaml.org,2002:float" if "." in text else "tag:yaml.org,2002:int"
    return dumper.represent_scalar(tag, text)  # pyright: ignore[reportUnknownMemberType]


_Dumper.add_representer(Decimal, _decimal)


def _set(data: dict[str, Any], path: str, value: object) -> None:
    parts = path.split(".")
    node: object = data
    for part in parts[:-1]:
        if isinstance(node, list):
            node = cast("list[object]", node)[int(part)]
        else:
            node = cast("dict[str, object]", node).setdefault(part, {})
        if not isinstance(node, (dict, list)):
            raise TuneError("invalid_spec", f"{path} does not lead to a mapping")
    if not isinstance(node, dict):
        raise TuneError("invalid_spec", f"{path} does not lead to a mapping")
    cast("dict[str, object]", node)[parts[-1]] = value


def tuned_text(text: str, values: Mapping[str, Decimal | int]) -> str:
    """Teks SKILL.md dengan nilai baru; playbook (body) tidak diubah satu karakter pun."""
    front, body = _split(text)
    try:
        data = exact_yaml(front)
    except ConfigError as exc:
        raise TuneError("invalid_spec", str(exc)[:200]) from None
    if not isinstance(data, dict):
        raise TuneError("invalid_spec", "frontmatter must be a mapping")
    raw = cast("dict[str, Any]", data)
    for path, value in values.items():
        _set(raw, path, value)
    dumped = yaml.dump(raw, Dumper=_Dumper, sort_keys=False, allow_unicode=True,
                       default_flow_style=None)  # fmt: skip
    return f"{_FENCE}\n{dumped}{_FENCE}\n{body}"
