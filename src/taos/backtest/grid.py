"""Grid parameter untuk `taos backtest sweep|walkforward` (F8, B48).

`--grid signals.0.fast=10,20,30` menunjuk satu field spesifikasi strategi lewat jalur titik
(indeks list berupa angka). Setiap nilai divalidasi skema Pydantic yang sama dengan `SKILL.md`, jadi
grid tidak bisa membuat strategi yang tidak bisa dimuat. Jumlah kombinasi dibatasi: makin banyak
kombinasi dicoba, makin besar peluang hasil terbaik hanya kebetulan (multiple testing).
"""

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

from pydantic import ValidationError

from taos.skills.loader import Strategy
from taos.skills.schema import StrategySpec

__all__ = [
    "MAX_COMBINATIONS",
    "GridAxis",
    "GridError",
    "ParamSet",
    "Variant",
    "apply_params",
    "expand",
    "format_params",
    "parse_grid",
]

MAX_COMBINATIONS = 200
# Hanya bagian keputusan strategi yang boleh disapu. Identitas, universe, dan timeframe tetap:
# data dimuat sekali untuk semua kombinasi, dan strategi yang dinilai harus strategi yang sama.
SWEEPABLE = frozenset({"signals", "stop", "sizing", "sides", "leverage"})

ParamSet = tuple[tuple[str, str], ...]  # (jalur, nilai mentah) sesuai urutan --grid


class GridError(ValueError):
    """Grid tidak valid atau terlalu besar."""


@dataclass(frozen=True)
class GridAxis:
    path: str
    values: tuple[str, ...]


@dataclass(frozen=True)
class Variant:
    params: ParamSet
    strategy: Strategy


def parse_grid(specs: Sequence[str], base: StrategySpec) -> tuple[GridAxis, ...]:
    axes: list[GridAxis] = []
    for spec in specs:
        axis = _parse_axis(spec)
        if any(a.path == axis.path for a in axes):
            raise GridError(f"--grid {axis.path} is given more than once")
        _check_path(base, axis.path)
        for value in axis.values:
            _check_value(base, axis.path, value)
        axes.append(axis)
    total = math.prod(len(a.values) for a in axes)
    if total > MAX_COMBINATIONS:
        raise GridError(
            f"{total} combinations exceed the limit of {MAX_COMBINATIONS};"
            " narrow the grid (more combinations make the best result more likely to be luck)"
        )
    return tuple(axes)


def _parse_axis(spec: str) -> GridAxis:
    path, sep, raw = spec.partition("=")
    path = path.strip()
    if not sep or not path:
        raise GridError(f"--grid '{spec}': expected path=v1,v2,...")
    values = tuple(v.strip() for v in raw.split(","))
    if any(not v for v in values):
        raise GridError(f"--grid {path}: empty value")
    if len(set(values)) != len(values):
        raise GridError(f"--grid {path}: duplicate value")
    return GridAxis(path, values)


def _check_path(base: StrategySpec, path: str) -> None:
    keys = path.split(".")
    if keys[0] not in SWEEPABLE:
        allowed = ", ".join(sorted(SWEEPABLE))
        raise GridError(f"--grid {path}: '{keys[0]}' cannot be swept (allowed: {allowed})")
    node: object = base.model_dump()
    for key in keys:
        node = _child(node, key, path)


def _child(node: object, key: str, path: str) -> object:
    if isinstance(node, dict) and key in node:
        return node[key]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(node, (list, tuple)) and key.isdigit() and int(key) < len(node):  # pyright: ignore[reportUnknownArgumentType]
        return node[int(key)]  # pyright: ignore[reportUnknownVariableType]
    raise GridError(f"--grid {path}: unknown path")


def _check_value(base: StrategySpec, path: str, value: str) -> None:
    """Nilai harus lolos validasi field-nya sendiri. Aturan lintas-field (mis. fast < slow)
    bergantung pada nilai lain, jadi diperiksa per kombinasi di `expand`."""
    try:
        apply_params(base, ((path, value),))
    except GridError as exc:
        if exc.args[1:] == ("model",):
            return  # lintas-field: diputuskan per kombinasi
        raise GridError(f"--grid {path}={value}: {exc.args[0]}") from None


def apply_params(base: StrategySpec, params: ParamSet) -> StrategySpec:
    data: object = base.model_dump()
    for path, value in params:
        data = _assign(data, path.split("."), value)
    try:
        return StrategySpec.model_validate(data)
    except ValidationError as exc:
        error = exc.errors()[0]
        leaf = str(error["loc"][-1]) if error["loc"] else ""
        kind = "field" if any(p.split(".")[-1] == leaf for p, _ in params) else "model"
        raise GridError(str(error["msg"]), kind) from None


def _assign(node: object, keys: list[str], value: str) -> object:
    """Salinan baru `node` dengan daun di `keys` diganti; masukan tidak diubah."""
    if not keys:
        return value
    head, rest = keys[0], keys[1:]
    if isinstance(node, dict):
        items: dict[str, object] = dict(node)  # pyright: ignore[reportUnknownArgumentType]
        return {**items, head: _assign(items[head], rest, value)}
    if isinstance(node, (list, tuple)):
        seq: list[object] = list(node)  # pyright: ignore[reportUnknownArgumentType]
        index = int(head)
        return [*seq[:index], _assign(seq[index], rest, value), *seq[index + 1 :]]
    raise GridError(f"unknown path at '{head}'")


def expand(base: Strategy, axes: Sequence[GridAxis]) -> tuple[tuple[Variant, ...], tuple[str, ...]]:
    """Semua kombinasi berurutan grid; kombinasi yang melanggar aturan lintas-field dilewati."""
    variants: list[Variant] = []
    skipped: list[str] = []
    for values in itertools.product(*(a.values for a in axes)):
        params: ParamSet = tuple(zip((a.path for a in axes), values, strict=True))
        try:
            spec = apply_params(base.spec, params) if params else base.spec
        except GridError as exc:
            skipped.append(f"{format_params(params)}: {exc.args[0]}")
            continue
        variants.append(Variant(params, replace(base, spec=spec)))
    if not variants:
        raise GridError("every grid combination is invalid: " + "; ".join(skipped[:3]))
    return tuple(variants), tuple(skipped)


def format_params(params: ParamSet) -> str:
    return " ".join(f"{path}={value}" for path, value in params) or "(strategy as written)"
