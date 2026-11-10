"""Muat strategi dari `skills/<nama>/SKILL.md` (FR-SKL-01).

Frontmatter diparse dengan YAML ketat config (kunci ganda dan angka aneh ditolak), lalu divalidasi
`StrategySpec`. Strategi yang rusak dilaporkan per file dan tidak pernah dijalankan; satu file
rusak tidak menghentikan strategi lain.
"""

from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from taos.config.loader import ConfigError, strict_yaml
from taos.skills.schema import StrategySpec

SKILL_FILE = "SKILL.md"
_FENCE = "---"


class StrategyError(Exception):
    """SKILL.md tidak valid."""


@dataclass(frozen=True)
class Strategy:
    spec: StrategySpec
    playbook: str
    path: Path


@dataclass(frozen=True)
class LoadReport:
    strategies: tuple[Strategy, ...]
    errors: tuple[tuple[Path, str], ...]

    def active(self) -> tuple[Strategy, ...]:
        return tuple(s for s in self.strategies if s.spec.status == "active")

    def runnable(self) -> tuple[Strategy, ...]:
        """`active` dan `watch` (B28: watch hanya boleh menutup posisinya)."""
        return tuple(s for s in self.strategies if s.spec.status in {"active", "watch"})


def parse_strategy(text: str, path: Path) -> Strategy:
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != _FENCE:
        raise StrategyError("SKILL.md must start with a '---' frontmatter block")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == _FENCE)
    except StopIteration:
        raise StrategyError("frontmatter is not closed with '---'") from None
    try:
        data = strict_yaml("\n".join(lines[1:end]))
    except ConfigError as exc:
        raise StrategyError(str(exc)) from None
    if not isinstance(data, dict):
        raise StrategyError("frontmatter must be a mapping")
    try:
        spec = StrategySpec.model_validate(data)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}" for e in exc.errors()
        )
        raise StrategyError(details) from None
    if spec.name != path.parent.name:
        raise StrategyError(f"name '{spec.name}' must match its folder '{path.parent.name}'")
    return Strategy(spec, "\n".join(lines[end + 1 :]).strip(), path)


def load_strategies(skills_dir: Path) -> LoadReport:
    strategies: list[Strategy] = []
    errors: list[tuple[Path, str]] = []
    if not skills_dir.is_dir():
        return LoadReport((), ())
    for path in sorted(skills_dir.glob(f"*/{SKILL_FILE}")):
        try:
            strategies.append(parse_strategy(path.read_text(encoding="utf-8"), path))
        except (StrategyError, OSError, UnicodeDecodeError) as exc:
            errors.append((path, str(exc)))
    return LoadReport(tuple(strategies), tuple(errors))


def prompt_index(strategies: tuple[Strategy, ...]) -> str:
    """Indeks ringkas strategi aktif untuk slot prompt (FR-SKL-02); isi penuh tidak masuk."""
    if not strategies:
        return "none"
    return "; ".join(
        f"{s.spec.name} ({s.spec.decision_mode}, {s.spec.timeframe}, {', '.join(s.spec.symbols)})"
        for s in strategies
    )
