"""Toolset `skill` (F5-3, FR-SKL-02/03): lihat strategi, tulis draft (B30).

Privat seperti `memory`: tidak pernah bersama `research`, agar konten luar tidak ditanam sebagai
strategi. Draft tidak pernah berjalan sampai operator mengaktifkannya.
"""

from pathlib import Path

from taos.skills.drafts import list_skills, view_skill, write_draft
from taos.tools.registry import ToolEntry, ToolRegistry

TOOLSET = "skill"
_NAME = {"type": "string", "pattern": "^[a-z0-9][a-z0-9-]{0,63}$"}


def register_skill_tools(registry: ToolRegistry, skills_dir: Path) -> None:
    def skill_list() -> list[dict[str, object]]:
        return list_skills(skills_dir)

    def skill_view(name: str) -> dict[str, object]:
        return view_skill(skills_dir, name)

    def skill_draft(name: str, content: str) -> dict[str, object]:
        path = write_draft(skills_dir, name, content)
        return {
            "saved": path.parent.name,
            "status": "draft",
            "next": "Drafts never run until the operator reviews and activates them.",
        }

    for name, description, properties, required, handler in (
        ("skill_list", "List strategies with status, mode, timeframe, and symbols.",
         {}, [], skill_list),
        ("skill_view", "Show a strategy's full SKILL.md and its reference files.",
         {"name": _NAME}, ["name"], skill_view),
        ("skill_draft",
         "Create or patch your own draft strategy (full SKILL.md text with frontmatter). "
         "It is saved as status draft, created_by agent.",
         {"name": _NAME, "content": {"type": "string", "minLength": 20, "maxLength": 20000}},
         ["name", "content"], skill_draft),
    ):  # fmt: skip
        registry.register(
            ToolEntry(
                name=name,
                toolset=TOOLSET,
                description=description,
                schema={
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
                handler=handler,
                untrusted_output=name != "skill_draft",  # isi skill bisa ditulis agent
            )
        )
