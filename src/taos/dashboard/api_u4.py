"""Bacaan editor strategi (U4b, B62): sumber SKILL.md, riwayat versi, diff, template.

Hanya-baca: berkas `skills/` lewat `strategy_file.read_live` (`O_RDONLY|O_NOFOLLOW`, symlink dan
berkas > 256 KiB ditolak) dan `strategy_versions` di state.db `mode=ro`. Isi dikirim PERSIS
(editor dan aktivasi butuh byte yang sama dengan sha256-nya); teks yang akan disensor redaktor
dikirim tersensor dengan `redacted: true` dan tidak bisa disimpan dari web.
"""

import difflib
import hashlib
import re
from importlib import resources
from pathlib import Path

from taos.dashboard.api_journal import Json, Result, Row, text
from taos.dashboard.apictx import ProfileContext, open_db
from taos.dashboard.apijson import ApiError, iso, safe_text
from taos.dashboard.skills_ro import describe
from taos.obs.redaction import redact_log
from taos.skills.loader import SKILL_FILE, StrategyError, parse_strategy
from taos.skills.source_check import MAX_SOURCE_BYTES, current_status, edit_mode, raw_field
from taos.skills.strategy_file import FileRefused, LiveFile, read_live

NOT_FOUND = ApiError(404, "not_found", "not found")
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_VERSION_ID = re.compile(r"[1-9][0-9]{0,15}")
MAX_DIFF = 64 * 1024
TEMPLATES = "taos.skills.examples"  # = webactions.strategy_edit.TEMPLATES
_VERSION_COLUMNS = (
    "id, sha256, kind, status, bytes, login, action_id, base_sha256, created_at, content"
)


def _live(ctx: ProfileContext, name: str) -> LiveFile:
    if not _NAME.fullmatch(name):
        raise NOT_FOUND
    try:
        live = read_live(ctx.paths.skills, name)
        _ = live.text
    except (FileRefused, OSError):
        raise NOT_FOUND from None  # tak ada, symlink, bukan berkas biasa: identik
    return live


def _shown(content: str) -> tuple[str, bool]:
    masked = redact_log(content)
    return masked, masked != content


def _state(ctx: ProfileContext, name: str) -> tuple[Row | None, Row | None]:
    """(review, staged tertunda); state.db belum siap = (None, None)."""
    try:
        with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
            review = conn.execute(
                "SELECT reviewed_at, sha256 FROM skill_reviews WHERE name = ?", (name,)
            ).fetchone()
            staged = conn.execute(
                "SELECT id, sha256, created_at, login FROM strategy_versions WHERE name = ?"
                " AND kind = 'staged' AND id > COALESCE((SELECT MAX(id) FROM strategy_versions"
                " WHERE name = ? AND kind NOT IN ('staged', 'baseline')), 0)"
                " ORDER BY id DESC LIMIT 1",
                (name, name),
            ).fetchone()
    except ApiError:
        return None, None
    return review, staged


def source(ctx: ProfileContext, name: str) -> Result:
    live = _live(ctx, name)
    content = live.text
    status = current_status(content, name)
    too_large = len(live.raw) > MAX_SOURCE_BYTES
    shown, redacted = _shown(content)
    mode, reason = edit_mode(status)
    if too_large or redacted:
        mode, reason = "refused", "too_large" if too_large else "redacted"
    review, staged = _state(ctx, name)
    data: Json = {
        **_identity(content, name, status), "sha256": live.sha256, "bytes": len(live.raw),
        "content": None if too_large else shown, "too_large": too_large, "redacted": redacted,
        "parse_error": _parse_error(content, name), "edit_mode": mode, "edit_reason": reason,
        "review": None if review is None else {
            "reviewed_at": iso(text(review[0])), "sha256_prefix": str(review[1])[:12],
            "matches_file": review[1] == live.sha256},
        "review_required": (raw_field(content, "created_by") or "operator") == "agent",
        "staged": None if staged is None else {
            "version_id": int(str(staged[0])), "sha256": str(staged[1]),
            "created_at": iso(str(staged[2])), "login": text(staged[3])},
    }  # fmt: skip
    return data, {}


def _identity(content: str, name: str, status: str | None) -> Json:
    try:
        spec = parse_strategy(content, ctx_path(name)).spec
    except StrategyError:
        return {"name": name, "status": status, "created_by": raw_field(content, "created_by"),
                "version": raw_field(content, "version")}  # fmt: skip
    return {"name": name, "status": spec.status, "created_by": spec.created_by,
            "version": spec.version}  # fmt: skip


def ctx_path(name: str) -> Path:
    """Path semu untuk parser: hanya nama folder yang dibandingkan dengan `name:`."""
    return Path(name) / SKILL_FILE


def _parse_error(content: str, name: str) -> str | None:
    try:
        parse_strategy(content, ctx_path(name))
    except StrategyError as exc:
        return safe_text(describe(str(exc)))
    return None


# --- riwayat ----------------------------------------------------------------------------------


def _version_json(row: Row, live_sha: str, reviewed: str | None) -> Json:
    vid, sha, kind, status, size, login, action, base, created = row[:9]
    return {
        "id": int(str(vid)), "sha256": str(sha), "kind": str(kind), "status": text(status),
        "bytes": int(str(size)), "login": text(login), "action_id": text(action),
        "base_sha256": text(base), "created_at": iso(str(created)), "live": sha == live_sha,
        "reviewed": reviewed is not None and sha == reviewed,
    }  # fmt: skip


def _reviewed_sha(conn_row: Row | None) -> str | None:
    return None if conn_row is None else str(conn_row[0])


def versions(ctx: ProfileContext, name: str) -> Result:
    live = _live(ctx, name)
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        rows = conn.execute(
            f"SELECT {_VERSION_COLUMNS} FROM strategy_versions WHERE name = ?"  # noqa: S608
            " ORDER BY id DESC LIMIT 30",
            (name,),
        ).fetchall()
        review = conn.execute("SELECT sha256 FROM skill_reviews WHERE name = ?", (name,)).fetchone()
    items = [_version_json(r, live.sha256, _reviewed_sha(review)) for r in rows]
    return items, {"limit": len(items), "next_cursor": None}


def _version_row(ctx: ProfileContext, name: str, raw_id: str) -> tuple[Row, str | None]:
    if not _VERSION_ID.fullmatch(raw_id):
        raise NOT_FOUND
    with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
        row = conn.execute(
            f"SELECT {_VERSION_COLUMNS} FROM strategy_versions WHERE name = ? AND id = ?",  # noqa: S608
            (name, int(raw_id)),
        ).fetchone()
        review = conn.execute("SELECT sha256 FROM skill_reviews WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise NOT_FOUND
    return row, _reviewed_sha(review)


def version(ctx: ProfileContext, name: str, raw_id: str) -> Result:
    live = _live(ctx, name)
    row, reviewed = _version_row(ctx, name, raw_id)
    shown, redacted = _shown(str(row[9]))
    return {**_version_json(row, live.sha256, reviewed), "content": shown,
            "redacted": redacted}, {}  # fmt: skip


def _side(ctx: ProfileContext, name: str, ref: str, live: LiveFile) -> tuple[Json, str]:
    if ref == "live":
        content = live.text
        return {"ref": "live", "sha256": live.sha256, "bytes": len(live.raw)}, content
    row, _ = _version_row(ctx, name, ref)
    return {"ref": ref, "sha256": str(row[1]), "bytes": int(str(row[4]))}, str(row[9])


def diff(ctx: ProfileContext, name: str) -> Result:
    live = _live(ctx, name)
    to_ref = ctx.query.text("to", max_len=16)
    if to_ref is None:
        raise ApiError(400, "bad_request", "to is required (a version id or live)")
    from_ref = ctx.query.text("from", max_len=16) or "live"
    left, a = _side(ctx, name, from_ref, live)
    right, b = _side(ctx, name, to_ref, live)
    lines = list(difflib.unified_diff(a.splitlines(keepends=True), b.splitlines(keepends=True),
                                      fromfile=from_ref, tofile=to_ref, n=3))  # fmt: skip
    body = [line for line in lines if not line.startswith(("---", "+++"))]
    raw = "".join(line if line.endswith("\n") else line + "\n" for line in lines)
    shown, _ = _shown(raw)
    data: Json = {
        "from": left, "to": right, "identical": a == b,
        "added": sum(1 for line in body if line.startswith("+")),
        "removed": sum(1 for line in body if line.startswith("-")),
        "diff": shown[:MAX_DIFF], "truncated": len(shown) > MAX_DIFF,
    }  # fmt: skip
    return data, {}


# --- template ---------------------------------------------------------------------------------


def templates(_ctx: ProfileContext) -> Result:
    items: list[Json] = []
    root = resources.files(TEMPLATES)
    for entry in sorted(root.iterdir(), key=lambda e: e.name):
        skill = entry.joinpath(SKILL_FILE)
        if not entry.is_dir() or not skill.is_file():
            continue
        raw = skill.read_bytes()
        content = raw.decode("utf-8")
        description = raw_description(content)
        items.append({"name": entry.name, "description": safe_text(description),
                      "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})  # fmt: skip
    return items, {"limit": len(items), "next_cursor": None}


def raw_description(content: str) -> str:
    for line in content.split("\n")[1:]:
        if line.startswith("description:"):
            return line.split(":", 1)[1].strip()[:300]
    return ""


def route(ctx: ProfileContext, parts: tuple[str, ...]) -> Result:
    """`strategies/{name}/source|versions|versions/{id}|diff` dan `strategy-templates`."""
    if parts == ("strategy-templates",):
        return templates(ctx)
    handlers = {"source": source, "versions": versions, "diff": diff}
    if len(parts) == 3 and parts[2] in handlers:
        return handlers[parts[2]](ctx, parts[1])
    if len(parts) == 4 and parts[2] == "versions":
        return version(ctx, parts[1], parts[3])
    raise NOT_FOUND


def is_u4_route(parts: tuple[str, ...]) -> bool:
    if parts == ("strategy-templates",):
        return True
    return len(parts) in {3, 4} and parts[0] == "strategies" and parts[2] in {
        "source", "versions", "diff"
    }  # fmt: skip
