"""Template pipeline di profil (`pipelines/<nama>.yaml|.yml|.json`) → DAG tugas.

Contoh (scan → N analis → sintesis):

    description: Pindai mayor lalu ringkas
    tasks:
      - {key: scan, kind: market_scan, payload: {timeframe: 1h, lookback: 24, top: 2}}
      - {key: ta1, kind: analyst_brief, after: [scan], payload: {role: technical_scanner, pick: 1}}
      - {key: ta2, kind: analyst_brief, after: [scan], payload: {role: technical_scanner, pick: 2}}
      - {key: final, kind: synthesis, after: [ta1, ta2], tolerate_failed: true}

Payload divalidasi per jenis saat dimuat; siklus dan dependensi asing ditolak sebelum masuk papan.
Angka pecahan (float YAML) ditolak: payload bawaan hanya memakai bilangan bulat dan teks.
"""

import json
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from taos.pipeline.board import KEY, NAME
from taos.pipeline.dag import DagError, check_dag
from taos.pipeline.model import DEFAULT_MAX_ATTEMPTS, TaskSpec
from taos.pipeline.payloads import PayloadError, validate_payload

FOLDER = "pipelines"
SUFFIXES = (".yaml", ".yml", ".json")
MAX_TASKS = 20
MAX_BYTES = 64_000
_STRICT = ConfigDict(frozen=True, extra="forbid")


class TemplateError(ValueError):
    """Template tidak ada atau tidak valid; pesannya aman untuk operator."""


class TemplateTask(BaseModel):
    model_config = _STRICT

    key: str = Field(pattern=KEY.pattern)
    kind: Literal["market_scan", "analyst_brief", "synthesis"]
    after: tuple[str, ...] = ()
    payload: dict[str, object] = Field(default_factory=dict[str, object])
    max_attempts: int = Field(default=DEFAULT_MAX_ATTEMPTS, ge=1, le=10)
    tolerate_failed: bool = False


class Template(BaseModel):
    model_config = _STRICT

    description: str = Field(default="", max_length=200)
    tasks: tuple[TemplateTask, ...] = Field(min_length=1, max_length=MAX_TASKS)


BUILTIN: dict[str, dict[str, object]] = {
    "scan-brief": {
        "description": "built-in: scan the allowlist, brief the top 2 movers, synthesise",
        "tasks": [
            {"key": "scan", "kind": "market_scan", "payload": {"top": 2}},
            {"key": "ta1", "kind": "analyst_brief", "after": ["scan"],
             "payload": {"role": "technical_scanner", "pick": 1}},
            {"key": "ta2", "kind": "analyst_brief", "after": ["scan"],
             "payload": {"role": "technical_scanner", "pick": 2}},
            {"key": "final", "kind": "synthesis", "after": ["ta1", "ta2"],
             "tolerate_failed": True},
        ],
    },
}  # fmt: skip


def load_template(profile_root: Path, name: str) -> Template:
    if not NAME.fullmatch(name):
        raise TemplateError(f"pipeline name {name!r} must match {NAME.pattern}")
    path = _find(profile_root / FOLDER, name)
    if path is None:
        if name in BUILTIN:
            return parse_template(BUILTIN[name])
        raise TemplateError(
            f"no pipeline {name!r}: create {profile_root / FOLDER / name}.yaml"
            f" (built-in: {', '.join(sorted(BUILTIN))})"
        )
    if path.stat().st_size > MAX_BYTES:
        raise TemplateError(f"{path.name} is larger than {MAX_BYTES} bytes")
    text = path.read_text(encoding="utf-8")
    try:
        raw: object = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise TemplateError(f"{path.name}: not valid YAML/JSON ({type(exc).__name__})") from None
    return parse_template(raw)


def _find(folder: Path, name: str) -> Path | None:
    for suffix in SUFFIXES:
        candidate = folder / f"{name}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def parse_template(raw: object) -> Template:
    try:
        template = Template.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(map(str, first["loc"]))
        raise TemplateError(f"template invalid at {where or 'top'}: {first['msg']}") from None
    tasks: list[TemplateTask] = []
    for task in template.tasks:
        try:
            normal = validate_payload(task.kind, task.payload).model_dump(mode="json")
        except PayloadError as exc:
            raise TemplateError(f"task {task.key}: {exc}") from None
        # Payload tersimpan = hasil validasi (mis. 2.0 YAML menjadi 2), bukan teks mentah.
        tasks.append(task.model_copy(update={"payload": normal}))
    template = template.model_copy(update={"tasks": tuple(tasks)})
    keys = [t.key for t in template.tasks]
    if len(set(keys)) != len(keys):
        raise TemplateError("task keys must be unique")
    try:
        check_dag({t.key: t.after for t in template.tasks})
    except DagError as exc:
        raise TemplateError(str(exc)) from None
    return template


def expand(template: Template) -> tuple[TaskSpec, ...]:
    return tuple(
        TaskSpec(
            key=t.key,
            kind=t.kind,
            payload=t.payload,
            after=t.after,
            max_attempts=t.max_attempts,
            tolerate_failed=t.tolerate_failed,
        )
        for t in template.tasks
    )
