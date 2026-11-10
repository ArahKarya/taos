"""Skill untuk agent (F5-3, B30): lihat strategi dan tulis draft.

Draft buatan agent selalu `status: draft` dan `created_by: agent`, apa pun isi yang dikirim.
Agent hanya boleh menambal draft miliknya sendiri; skill operator dan draft yang sudah diaktifkan
operator tidak bisa ditimpa (buat versi baru dengan nama lain). Hanya operator yang mengaktifkan.
"""

import hashlib
import os
import re
from pathlib import Path

import yaml

from taos.skills.loader import SKILL_FILE, StrategyError, parse_strategy

MAX_SKILL_BYTES = 20_000
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_FENCE = "---"


class DraftError(ValueError):
    """Skill ditolak; pesannya aman ditampilkan ke agent."""


def write_draft(skills_dir: Path, name: str, content: str) -> Path:
    if len(content.encode("utf-8")) > MAX_SKILL_BYTES:
        raise DraftError(f"SKILL.md is larger than {MAX_SKILL_BYTES} bytes")
    path = skill_path(skills_dir, name)
    try:
        strategy = parse_strategy(content, path)
    except StrategyError as exc:
        raise DraftError(f"invalid SKILL.md: {exc}") from None
    if path.exists():
        _check_overwrite(path)
    elif path.parent.exists():
        # Folder disiapkan operator (scripts/, references/) tanpa SKILL.md: bukan milik agent.
        raise DraftError(f"folder {name} already exists without SKILL.md; use another name")
    frontmatter = strategy.spec.model_dump(mode="json", exclude_defaults=False)
    # pinned hanya keputusan operator: draft agent tidak bisa melindungi diri dari kurator.
    frontmatter.update(status="draft", created_by="agent", pinned=False)
    text = "\n".join(
        [_FENCE, yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).rstrip(),
         _FENCE, strategy.playbook, ""]
    )  # fmt: skip
    parse_strategy(text, path)  # hasil tulis ulang harus tetap valid
    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomik: loader/operator tidak pernah membaca file setengah jadi (review #97, L4).
    tmp = path.with_name(f".{SKILL_FILE}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def view_skill(skills_dir: Path, name: str) -> dict[str, object]:
    path = skill_path(skills_dir, name)
    if not path.is_file():
        raise DraftError(f"skill {name!r} not found")
    folder = path.parent
    return {
        "name": name,
        "content": path.read_text(encoding="utf-8")[:MAX_SKILL_BYTES],
        "references": _files(folder / "references"),
        "scripts": _files(folder / "scripts"),  # B32: hanya daftar, tidak pernah dieksekusi
    }


def list_skills(skills_dir: Path) -> list[dict[str, object]]:
    if not skills_dir.is_dir():
        return []
    listed: list[dict[str, object]] = []
    for path in sorted(skills_dir.glob(f"*/{SKILL_FILE}")):
        try:
            spec = parse_strategy(path.read_text(encoding="utf-8"), path).spec
        except (StrategyError, OSError, UnicodeDecodeError) as exc:
            listed.append({"name": path.parent.name, "error": str(exc)[:200]})
            continue
        listed.append({
            "name": spec.name, "status": spec.status, "created_by": spec.created_by,
            "decision_mode": spec.decision_mode, "timeframe": spec.timeframe,
            "symbols": list(spec.symbols), "description": spec.description,
        })  # fmt: skip
    return listed


def skill_path(skills_dir: Path, name: str) -> Path:
    if not _NAME.fullmatch(name):
        raise DraftError(f"invalid skill name {name!r}")
    root = skills_dir.resolve()
    path = (root / name / SKILL_FILE).resolve()
    if path.parent.parent != root or not name or name.startswith("."):
        raise DraftError(f"invalid skill name {name!r}")
    return path


def _check_overwrite(path: Path) -> None:
    try:
        current = parse_strategy(path.read_text(encoding="utf-8"), path).spec
    except (StrategyError, OSError, UnicodeDecodeError):
        raise DraftError(f"{path.parent.name} exists and is unreadable; use a new name") from None
    if current.created_by != "agent":
        raise DraftError(f"{current.name} belongs to the operator; create a new skill name")
    if current.status != "draft":
        raise DraftError(
            f"{current.name} is {current.status} (the operator activated it); "
            "create a new version under another name"
        )


def _files(folder: Path) -> list[str]:
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if p.is_file())[:50]
