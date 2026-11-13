"""Detail strategi dan strategi yang gagal dimuat (U2, B59), dari `<profil>/skills/` + state.db.

Frontmatter dibaca dengan loader yang sama dengan daemon (`skills.loader`). Playbook dikirim
sebagai sumber Markdown yang sudah disensor dan dibatasi; UI merendernya sebagai teks. Hasil
backtest tidak disimpan proyek (dicetak CLI / CSV pilihan operator), jadi tidak pernah dikarang.
"""

import hashlib
import re
from decimal import Decimal
from typing import cast

from pydantic import BaseModel

from taos.dashboard.api_journal import Json, Result, text
from taos.dashboard.api_state import last_signal
from taos.dashboard.api_u3 import recent_backtests
from taos.dashboard.apictx import ProfileContext, open_db
from taos.dashboard.apijson import ApiError, dec, iso, safe_clip, safe_text
from taos.dashboard.skills_ro import load_strategies
from taos.skills.loader import SKILL_FILE, Strategy
from taos.skills.schema import EventSignal, is_filter

_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
PLAYBOOK_MAX = 32 * 1024
CURATION_ROWS = 10
MAX_ERRORS = 200
NOT_FOUND = ApiError(404, "not_found", "not found")


def plain(value: object) -> object:
    """Nilai frontmatter ke JSON: Decimal jadi string, teks disensor, tanpa float."""
    if isinstance(value, Decimal):
        return dec(value)
    if isinstance(value, str):
        return safe_text(value)
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in cast("dict[object, object]", value).items()}
    if isinstance(value, list | tuple):
        return [plain(v) for v in cast("list[object]", value)]
    return value


def _part(model: BaseModel) -> Json:
    params = model.model_dump(mode="python")
    kind = params.pop("type")
    return {"type": kind, "params": plain(params)}


def _signal(model: BaseModel) -> Json:
    part = _part(model)
    params = cast("Json", part["params"])
    if isinstance(model, EventSignal):
        params["declared_role"] = params.pop("role")
    # B52a: regime dan event selalu filter, apa pun yang tertulis di berkas.
    role = "filter" if is_filter(model) else "trigger"  # pyright: ignore[reportArgumentType]
    return {"type": part["type"], "role": role, "params": params}


def _playbook(raw: str) -> Json:
    size = len(raw.encode("utf-8"))
    markdown, cut = safe_clip(raw, raw_limit=PLAYBOOK_MAX * 2, limit=PLAYBOOK_MAX)
    return {"markdown": markdown, "bytes": size, "truncated": cut}


def find_strategy(ctx: ProfileContext, name: str) -> Strategy:
    """Strategi profil ini; nama tidak sah atau tidak ada = 404 `not_found` yang sama."""
    if not _NAME.fullmatch(name):
        raise NOT_FOUND
    report = load_strategies(ctx.paths.skills)
    found = next((s for s in report.strategies if s.spec.name == name), None)
    if found is None:
        raise NOT_FOUND
    return found


def _state_parts(ctx: ProfileContext, strategy: Strategy) -> tuple[Json | None, list[Json]]:
    """(review, curation) dari state.db; tanpa state.db = (None, [])."""
    if not ctx.paths.state_db.is_file():
        return None, []
    name = strategy.spec.name
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        review = conn.execute(
            "SELECT reviewed_at, sha256 FROM skill_reviews WHERE name = ?", (name,)
        ).fetchone()
        rows = conn.execute(
            "SELECT evaluated_at, verdict, status_before, status_after, detail"
            " FROM strategy_curation WHERE name = ? ORDER BY id DESC LIMIT ?",
            (name, CURATION_ROWS),
        ).fetchall()
    current = hashlib.sha256(strategy.path.read_bytes()).hexdigest()
    review_json: Json | None = None
    if review is not None:
        review_json = {"reviewed_at": iso(text(review[0])), "matches_file": review[1] == current}
    curation: list[Json] = [
        {"evaluated_at": iso(str(r[0])), "verdict": str(r[1]), "status_before": str(r[2]),
         "status_after": str(r[3]), "detail": safe_text(r[4])}
        for r in rows
    ]  # fmt: skip
    return review_json, curation


def detail(ctx: ProfileContext, name: str) -> Result:
    strategy = find_strategy(ctx, name)
    spec = strategy.spec
    review, curation = _state_parts(ctx, strategy)
    data: Json = {
        "name": spec.name,
        "version": spec.version,
        "description": safe_text(spec.description),
        "status": spec.status,
        "pinned": spec.pinned,
        "created_by": spec.created_by,
        "decision_mode": spec.decision_mode,
        "timeframe": spec.timeframe,
        "schedule": spec.schedule,
        "symbols": list(spec.symbols),
        "venues": list(spec.venues),
        "sides": spec.sides,
        "leverage": dec(spec.leverage),
        "signals": [_signal(s) for s in spec.signals],
        "stop": _part(spec.stop),
        "sizing": _part(spec.sizing),
        "risk_overrides": {k: dec(v) for k, v in sorted(spec.risk_overrides.items())},
        "playbook": _playbook(strategy.playbook),
        "review": review,
        "curation": curation,
        "last_signal": last_signal(ctx, spec.name),
        "backtests": _backtests(ctx, spec.name),
    }
    return data, {}


def _backtests(ctx: ProfileContext, name: str) -> Json:
    """U3: job backtest web tersimpan (5 terakhir). state.db belum siap = daftar kosong + kode."""
    try:
        recent = recent_backtests(ctx, name)
    except ApiError:
        return {"persisted": True, "note_code": "state_unavailable", "recent": []}
    return {"persisted": True, "note_code": None, "recent": recent}


def errors(ctx: ProfileContext) -> Result:
    report = load_strategies(ctx.paths.skills)
    items = [
        {"folder": safe_text(path.parent.name), "file": SKILL_FILE, "error": safe_text(message)}
        for path, message in sorted(report.errors, key=lambda e: e[0].parent.name)
    ][:MAX_ERRORS]
    return items, {"limit": len(items), "next_cursor": None}
