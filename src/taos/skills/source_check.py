"""Validasi teks SKILL.md dengan nomor baris (U4b, B62): parser, skema, dan dry-run aktivasi yang
SAMA dengan daemon (`loader.parse_strategy`, `activation.dry_run`), tanpa menulis apa pun.

Dipakai dashboard (`POST strategies/validate`) dan daemon (simpan/aktivasi). Pesan error YAML hanya
menyisakan posisi: cuplikan isi berkas yang biasa disertakan parser tidak dikirim balik.
"""

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

from taos.config.schema import TaosConfig
from taos.skills.activation import dry_run, explain
from taos.skills.loader import SKILL_FILE, Strategy, StrategyError, parse_strategy

MAX_SOURCE_BYTES = 20_000  # = batas draft agent (drafts.MAX_SKILL_BYTES)
_FENCE = "---"
_YAML_POSITION = re.compile(r"line (\d+), column (\d+)")
_FIELD_LINE = re.compile(r"^([a-z_]+):\s*([A-Za-z0-9_.-]+)\s*(#.*)?$")
_OVERRIDE_NAME = re.compile(r"risk override '?([a-z_]+)'?")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(frozen=True)
class Problem:
    code: str
    message: str
    line: int | None = None
    path: str | None = None

    def json(self) -> dict[str, object]:
        return {"code": self.code, "message": self.message, "line": self.line, "path": self.path}


@dataclass(frozen=True)
class Checked:
    sha256: str
    size: int
    errors: tuple[Problem, ...]
    notes: tuple[str, ...]
    strategy: Strategy | None

    @property
    def valid(self) -> bool:
        return not self.errors


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def raw_field(text: str, key: str) -> str | None:
    """Nilai polos satu kunci tingkat atas frontmatter, juga untuk berkas yang tidak lolos skema.
    Kunci ganda / tidak ada / bukan nilai polos = None."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != _FENCE:
        return None
    found: list[str] = []
    for line in lines[1:]:
        if line.strip() == _FENCE:
            break
        match = _FIELD_LINE.match(line)
        if match and match.group(1) == key:
            found.append(match.group(2))
        elif line.startswith(f"{key}:"):
            return None
    return found[0] if len(found) == 1 else None


def raw_status(text: str) -> str | None:
    return raw_field(text, "status")


def current_status(text: str, folder: str) -> str | None:
    """Status berkas: hasil parse, atau baris `status:` mentah bila berkas tidak lolos skema."""
    try:
        return parse_strategy(text, Path(folder) / SKILL_FILE).spec.status
    except StrategyError:
        return raw_status(text)


EditMode = tuple[str, str | None]


def edit_mode(status: str | None) -> EditMode:
    """Aturan B62: draft = tulis berkas; active/watch (dan status tak dikenal, fail-closed) =
    versi staged; archived = ditolak sampai dipulihkan ke draft."""
    if status == "draft":
        return "file", None
    if status == "archived":
        return "refused", "archived"
    return "staged", None


def check_source(text: str, folder: str, config: TaosConfig | None, *, dry: bool = True) -> Checked:
    """`dry` = juga dry-run aktivasi terhadap `config` (None = config tak terbaca: tidak valid).
    `dry=False` hanya parse + skema (cukup untuk menyimpan draft)."""
    digest = sha256_text(text)
    size = len(text.encode("utf-8"))
    early = _early_problems(text, size)
    if early:
        return Checked(digest, size, early, (), None)
    path = Path(folder) / SKILL_FILE
    try:
        strategy = parse_strategy(text, path)
    except StrategyError as exc:
        return Checked(digest, size, tuple(_parse_problems(text, str(exc))), (), None)
    if not dry:
        return Checked(digest, size, (), tuple(explain(strategy)), strategy)
    if config is None:
        problem = Problem("config", "profile config is not readable; dry-run not possible")
        return Checked(digest, size, (problem,), (), strategy)
    problems = tuple(_dry_problem(text, p) for p in dry_run(strategy, config))
    return Checked(digest, size, problems, tuple(explain(strategy)), strategy)


def _early_problems(text: str, size: int) -> tuple[Problem, ...]:
    if size > MAX_SOURCE_BYTES:
        return (Problem("too_large", f"SKILL.md is larger than {MAX_SOURCE_BYTES} bytes"),)
    if _CONTROL.search(text):
        return (Problem("encoding", "control characters (other than tab/newline) are refused"),)
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[0].strip() != _FENCE:
        return (Problem("frontmatter", "SKILL.md must start with a '---' line", 1),)
    if not any(line.strip() == _FENCE for line in lines[1:]):
        return (Problem("frontmatter", "frontmatter is not closed with '---'", len(lines)),)
    return ()


def _frontmatter(text: str) -> str:
    lines = text.replace("\r\n", "\n").split("\n")
    end = next(i for i in range(1, len(lines)) if lines[i].strip() == _FENCE)
    return "\n".join(lines[1:end])


def _parse_problems(text: str, message: str) -> list[Problem]:
    if "invalid YAML" in message or "YAML" in message:
        found = _YAML_POSITION.findall(message)
        if not found:
            return [Problem("yaml", "invalid YAML")]
        line, column = (int(v) for v in found[-1])
        return [Problem("yaml", f"invalid YAML at line {line + 1}, column {column}", line + 1)]
    if message.startswith("name '"):
        return [Problem("name", message, locate(text, ("name",)), "name")]
    problems: list[Problem] = []
    for part in message.split("; "):
        loc, _, detail = part.partition(": ")
        keys = tuple(_key(k) for k in loc.split(".")) if detail and loc != "(root)" else ()
        problems.append(Problem("schema", part, locate(text, keys), loc if keys else None))
    return problems


def _key(raw: str) -> str | int:
    return int(raw) if raw.isdigit() else raw


def locate(text: str, keys: Sequence[str | int]) -> int | None:
    """Baris (1-based, di berkas) node terdalam yang masih ditemukan di jalur `keys`."""
    try:
        composed: object = yaml.compose(_frontmatter(text), Loader=yaml.SafeLoader)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    except (yaml.YAMLError, StopIteration):
        return None
    if not isinstance(composed, yaml.Node):
        return None
    node: yaml.Node = composed
    line = _line(node)
    for key in keys:
        child = _child(node, key)
        if child is None:
            break
        node, line = child, _line(child)
    return line + 2  # +1 baris pagar `---`, +1 karena 1-based


def _line(node: yaml.Node) -> int:
    mark: object = node.start_mark  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return int(getattr(mark, "line", 0))


def _child(node: yaml.Node, key: str | int) -> yaml.Node | None:
    if isinstance(node, yaml.MappingNode):
        for key_node, value in node.value:  # pyright: ignore[reportUnknownVariableType]
            if isinstance(key_node, yaml.ScalarNode) and key_node.value == str(key):
                found: yaml.Node = value  # pyright: ignore[reportUnknownVariableType]
                return found
        return None
    if isinstance(node, yaml.SequenceNode) and isinstance(key, int):
        items: list[yaml.Node] = node.value  # pyright: ignore[reportUnknownMemberType, reportAssignmentType]
        return items[key] if 0 <= key < len(items) else None
    return None


def _dry_problem(text: str, message: str) -> Problem:
    if message.startswith("schedule:"):
        return Problem("schedule", message, locate(text, ("schedule",)), "schedule")
    if message.startswith("risk_overrides:"):
        found = _OVERRIDE_NAME.search(message)
        keys: tuple[str, ...] = ("risk_overrides", found.group(1)) if found else ("risk_overrides",)
        return Problem("risk_overrides", message, locate(text, keys), ".".join(keys))
    if message.startswith("symbols"):
        return Problem("symbols", message, locate(text, ("symbols",)), "symbols")
    if message.startswith("venues"):
        return Problem("venues", message, locate(text, ("venues",)), "venues")
    if message.startswith("regime funding"):
        return Problem("funding", message, locate(text, ("signals",)), "signals")
    return Problem("event_source", message, locate(text, ("signals",)), "signals")


def loosens(problems: Sequence[Problem]) -> bool:
    """Override yang MELONGGARKAN batas profil (bukan sekadar kunci yang tak dikenal)."""
    return any(p.code == "risk_overrides" and "loosen" in p.message for p in problems)
