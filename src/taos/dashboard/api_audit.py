"""`GET /profiles/{p}/audit` (U2, B59): satu feed kronologis apa yang dilakukan operator/sistem.

Hanya kejadian yang memang tercatat di skema journal (lihat `docs/specs/U2-ui-api.md` §2); tidak
ada yang dikarang. Tiap sumber adalah satu SELECT keyset (`waktu, rowid`) atas indeksnya sendiri;
hasil semua sumber digabung di Python dan dipotong ke `limit`. Kunci urut gabungan
`(waktu mentah, sumber, rowid)`: waktu disimpan semua penulis sebagai `datetime.isoformat()` UTC
(`+00:00`), sehingga urutan teks = urutan waktu, juga lintas tabel.
"""

import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import cast

from taos.dashboard import audit_scan
from taos.dashboard.api_journal import Json, Result, Row, num, text
from taos.dashboard.api_research import trigger_kind
from taos.dashboard.apictx import ProfileContext, open_db
from taos.dashboard.apijson import ApiError, iso, safe_clip, safe_text
from taos.dashboard.paging import decode_cursor, encode_cursor

type Cursor = tuple[str, str, int] | None
type Builder = Callable[[Row], Json]

LOSS_LIMIT_TRIGGERS = frozenset({"R15", "R16"})
MAX_ENTRY = 300


@dataclass(frozen=True)
class Source:
    kind: str
    db: str  # "trades" | "state"
    sql: str  # kolom 0 = waktu mentah, kolom 1 = rowid; `{bound}` = klausa cursor
    at: str  # kolom waktu (dengan alias) untuk klausa cursor
    rowid: str
    build: Builder
    params: tuple[object, ...] = ()


def _item(kind: str, code: str, actor: object, ref: tuple[str, object], **extra: object) -> Json:
    fields = cast("Json", extra.pop("fields", {}))
    return {
        "id": f"{kind}:{ref[1]}",
        "kind": kind,
        "summary_code": code,
        "actor": safe_text(actor) or "system",
        "venue": text(extra.get("venue")),
        "symbol": text(extra.get("symbol")),
        "ref": {"type": ref[0], "id": str(ref[1])},
        "fields": fields,
    }


# --- pembangun item per sumber -------------------------------------------------------------


def _kill(row: Row) -> Json:
    _at, _rowid, kid, scope, venue, mode, action, trigger, actor = row
    code = f"{mode}_{action}"
    if action == "on" and trigger in LOSS_LIMIT_TRIGGERS:
        code = "loss_limit_trip"
    fields = {"scope": scope, "mode": mode, "action": action, "trigger": safe_text(trigger)}
    return _item("kill_switch", code, actor, ("kill_switch_event", kid), venue=venue,
                 fields=fields)  # fmt: skip


def _waiver(row: Row) -> Json:
    _at, _rowid, venue, tx_id, actor, reason, symbol = row
    fields = {"tx_id": safe_text(tx_id), "reason": safe_text(reason)}
    return _item("tx_fee_waiver", "tx_fee_waived", actor, ("tx_fee", f"{venue}:{tx_id}"),
                 venue=venue, symbol=symbol, fields=fields)  # fmt: skip


def _diff_count(raw: object) -> int:
    try:
        value: object = json.loads(str(raw))
    except ValueError:
        return 0
    return len(cast("list[object]", value)) if isinstance(value, list) else 0


def _reconciliation(row: Row) -> Json:
    _at, _rowid, rid, venue, status, diffs = row
    fields = {"status": status, "diffs": _diff_count(diffs)}
    return _item("reconciliation", f"reconciliation_{status}", "system", ("reconciliation", rid),
                 venue=venue, fields=fields)  # fmt: skip


def _operator_order(row: Row) -> Json:
    _at, _rowid, iid, venue, symbol, side, kind, qty, reduce_only, outcome, failed, oid = row
    fields = {
        "side": side,
        "type": kind,
        "qty": num(qty),
        "reduce_only": bool(reduce_only),
        "outcome": text(outcome),
        "failed_check": text(failed),
        "order_id": text(oid),
    }
    return _item("operator_order", "operator_order", "operator", ("order_intent", iid),
                 venue=venue, symbol=symbol, fields=fields)  # fmt: skip


def _guardian(row: Row) -> Json:
    _at, _rowid, gid, event, price, position, venue, symbol = row
    fields = {"event": event, "price": num(price), "position_id": text(position)}
    return _item("guardian", f"guardian_{event}", "guardian", ("guardian_event", gid),
                 venue=venue, symbol=symbol, fields=fields)  # fmt: skip


def _curation(row: Row) -> Json:
    _at, rowid, name, verdict, before, after, detail = row
    fields = {"strategy": name, "verdict": verdict, "status_before": before,
              "status_after": after, "detail": safe_text(detail)}  # fmt: skip
    return _item("strategy_curation", "strategy_status_changed", "curator",
                 ("strategy_curation", rowid), fields=fields)  # fmt: skip


def _review(row: Row) -> Json:
    _at, _rowid, name, sha = row
    fields = {"strategy": name, "sha256_prefix": str(sha)[:12]}
    return _item("strategy_review", "strategy_activated", "operator", ("strategy", name),
                 fields=fields)  # fmt: skip


def _proposal(row: Row) -> Json:
    _at, rowid, status, entry = row
    clipped = safe_clip(str(entry), raw_limit=MAX_ENTRY * 2, limit=MAX_ENTRY)[0]
    fields = {"status": status, "entry": clipped}
    return _item("memory_proposal", f"memory_proposal_{status}", "operator",
                 ("memory_proposal", rowid), fields=fields)  # fmt: skip


def _pipeline(row: Row) -> Json:
    _at, _rowid, rid, name, trigger, status = row
    kind = trigger_kind(str(trigger))
    fields = {"name": safe_text(name), "trigger_kind": kind, "status": status}
    actor = kind if kind in {"webhook", "web"} else "operator"
    return _item("pipeline_run", "pipeline_run_started", actor, ("pipeline_run", rid),
                 fields=fields)  # fmt: skip


def _webhook(row: Row) -> Json:
    _at, _rowid, sid, status = row
    return _item("webhook_session", "webhook_wake", "webhook", ("agent_session", sid),
                 fields={"session_id": str(sid), "status": status})  # fmt: skip


_WEB_CODES = {"done": "web_action_done", "accepted": "web_action_done",
              "refused": "web_action_refused", "failed": "web_action_failed"}  # fmt: skip


def _web_action(row: Row) -> Json:
    """U3 (B60): aksi tulis web (`ui_actions`), juga yang ditolak."""
    _at, _rowid, aid, action, login, node, node_id, peer, status, code, detail = row
    fields = {
        "action": action, "result_code": text(code), "login": text(login), "node": text(node),
        "node_id": text(node_id), "peer": text(peer), "detail": safe_text(detail),
    }  # fmt: skip
    summary = _WEB_CODES.get(str(status), "web_action_failed")
    if code == "refusals_suppressed":  # review M3: baris agregat banjir penolakan
        summary = "web_action_refusals_suppressed"
    return _item("web_action", summary, f"web:{login or '-'}", ("ui_action", aid), fields=fields)


def _settings_change(row: Row) -> Json:
    """U4a (B61): penulisan config/.env, penundaan, restart, rollback. Tidak pernah nilai."""
    _at, _rowid, sid, kind, action_id, login, paths, secret, *hashes, backup, detail = row
    try:
        loaded: object = json.loads(str(paths or "[]"))
    except ValueError:
        loaded = []
    items = cast("list[object]", loaded) if isinstance(loaded, list) else []
    fields = {
        "action_id": text(action_id), "login": text(login),
        "paths": [safe_text(str(p)[:100]) for p in items[:40]], "secret": text(secret),
        "old_file_hash": text(hashes[0]), "new_file_hash": text(hashes[1]),
        "old_config_hash": text(hashes[2]), "new_config_hash": text(hashes[3]),
        "backup": safe_text(backup), "detail": safe_text(detail),
    }  # fmt: skip
    actor = f"web:{login}" if login else "system"
    return _item("settings_change", str(kind), actor, ("settings_change", sid), fields=fields)


_VERSION_CODES = {"created": "strategy_created", "saved": "strategy_saved",
                  "staged": "strategy_staged", "activated": "strategy_version_activated",
                  "archived": "strategy_archived", "restored": "strategy_restored"}  # fmt: skip


def _strategy_version(row: Row) -> Json:
    """U4b (B62): perubahan isi/status SKILL.md dari editor web (`strategy_versions`)."""
    _at, vid, name, kind, status, sha, base, login, action = row
    fields = {
        "strategy": name, "version_id": int(str(vid)), "kind": kind, "status": text(status),
        "sha256_prefix": str(sha)[:12], "base_sha256_prefix": text(base) and str(base)[:12],
        "action_id": text(action),
    }  # fmt: skip
    code = _VERSION_CODES.get(str(kind), "strategy_saved")
    return _item("strategy_version", code, f"web:{login or '-'}", ("strategy_version", vid),
                 fields=fields)  # fmt: skip


def _promotion(row: Row) -> Json:
    """U5 (B63): promosi/demosi mode (web dan CLI), juga yang ditolak aturan."""
    _at, _rowid, pid, event, from_mode, to_mode, code, source, stage, detail, actor = row
    fields = {
        "event": event, "from_mode": text(from_mode), "to_mode": text(to_mode),
        "code": text(code), "source": source, "stage_id": text(stage),
        "detail": safe_text(detail),
    }  # fmt: skip
    return _item("promotion", f"promotion_{event}", actor, ("promotion_event", pid),
                 fields=fields)  # fmt: skip


# --- SQL per sumber ------------------------------------------------------------------------

SOURCES: tuple[Source, ...] = (
    Source("kill_switch", "trades",
           "SELECT k.at, k.rowid, k.id, k.scope, k.venue, k.mode, k.action, k.trigger, k.actor"
           " FROM kill_switch_events k WHERE 1 = 1 {bound} ORDER BY k.at DESC, k.rowid DESC"
           " LIMIT ?", "k.at", "k.rowid", _kill),
    Source("tx_fee_waiver", "trades",
           "SELECT w.at, w.rowid, w.venue, w.tx_id, w.actor, w.reason, f.symbol"
           " FROM tx_fee_waivers w LEFT JOIN tx_fees f ON f.venue = w.venue AND f.tx_id = w.tx_id"
           " WHERE 1 = 1 {bound} ORDER BY w.at DESC, w.rowid DESC LIMIT ?",
           "w.at", "w.rowid", _waiver),
    Source("operator_order", "trades",
           "SELECT i.created_at, i.rowid, i.id, i.venue, i.symbol, i.side, i.type, i.qty,"
           " i.reduce_only, r.decision, r.failed_check,"
           " (SELECT o.id FROM orders o WHERE o.intent_id = i.id ORDER BY o.rowid LIMIT 1)"
           " FROM order_intents i LEFT JOIN risk_decisions r ON r.id = (SELECT r2.id"
           "  FROM risk_decisions r2 WHERE r2.intent_id = i.id ORDER BY r2.rowid DESC LIMIT 1)"
           " WHERE i.origin = 'operator' {bound} ORDER BY i.created_at DESC, i.rowid DESC LIMIT ?",
           "i.created_at", "i.rowid", _operator_order),
    Source("guardian", "trades",
           "SELECT g.at, g.rowid, g.id, g.event, g.price, g.position_id, p.venue, p.symbol"
           " FROM guardian_events g LEFT JOIN positions p ON p.id = g.position_id"
           " WHERE g.event != 'registered' {bound} ORDER BY g.at DESC, g.rowid DESC LIMIT ?",
           "g.at", "g.rowid", _guardian),
    Source("strategy_curation", "state",
           "SELECT u.evaluated_at, u.id, u.name, u.verdict, u.status_before, u.status_after,"
           " u.detail FROM strategy_curation u WHERE u.status_before != u.status_after {bound}"
           " ORDER BY u.evaluated_at DESC, u.id DESC LIMIT ?", "u.evaluated_at", "u.id", _curation),
    Source("strategy_review", "state",
           "SELECT v.reviewed_at, v.rowid, v.name, v.sha256 FROM skill_reviews v WHERE 1 = 1"
           " {bound} ORDER BY v.reviewed_at DESC, v.rowid DESC LIMIT ?",
           "v.reviewed_at", "v.rowid", _review),
    Source("memory_proposal", "state",
           "SELECT q.decided_at, q.id, q.status, q.entry FROM memory_proposals q"
           " WHERE q.decided_at IS NOT NULL AND q.status != 'pending' {bound}"
           " ORDER BY q.decided_at DESC, q.id DESC LIMIT ?", "q.decided_at", "q.id", _proposal),
    Source("pipeline_run", "state",
           "SELECT n.created_at, n.rowid, n.id, n.name, n.trigger, n.status FROM pipeline_runs n"
           " WHERE substr(n.trigger, 1, 9) != 'schedule:' {bound}"
           " ORDER BY n.created_at DESC, n.rowid DESC LIMIT ?", "n.created_at", "n.rowid",
           _pipeline),
    Source("webhook_session", "state",
           "SELECT h.started_at, h.rowid, h.id, h.status FROM sessions h"
           " WHERE h.origin = 'webhook' {bound} ORDER BY h.started_at DESC, h.rowid DESC LIMIT ?",
           "h.started_at", "h.rowid", _webhook),
    Source("web_action", "state",
           "SELECT a.created_at, a.rowid, a.id, a.action, a.login, a.node, a.node_id, a.peer,"
           " a.status, a.result_code, a.detail FROM ui_actions a WHERE a.status != 'pending'"
           " {bound} ORDER BY a.created_at DESC, a.rowid DESC LIMIT ?", "a.created_at",
           "a.rowid", _web_action),
    Source("settings_change", "state",
           "SELECT c.created_at, c.rowid, c.id, c.kind, c.action_id, c.login, c.paths, c.secret,"
           " c.old_file_hash, c.new_file_hash, c.old_config_hash, c.new_config_hash, c.backup,"
           " c.detail FROM settings_changes c WHERE 1 = 1 {bound}"
           " ORDER BY c.created_at DESC, c.rowid DESC LIMIT ?", "c.created_at", "c.rowid",
           _settings_change),
    Source("strategy_version", "state",
           "SELECT s.created_at, s.id, s.name, s.kind, s.status, s.sha256, s.base_sha256,"
           " s.login, s.action_id FROM strategy_versions s WHERE s.kind != 'baseline' {bound}"
           " ORDER BY s.created_at DESC, s.id DESC LIMIT ?", "s.created_at", "s.id",
           _strategy_version),
    Source("promotion", "state",
           "SELECT p.at, p.rowid, p.id, p.event, p.from_mode, p.to_mode, p.code, p.source,"
           " p.stage_id, p.detail, p.actor FROM promotion_events p WHERE 1 = 1 {bound}"
           " ORDER BY p.at DESC, p.rowid DESC LIMIT ?", "p.at", "p.rowid", _promotion),
)  # fmt: skip
CONFIG_CACHE = audit_scan.CONFIG_CACHE
KINDS = tuple(sorted({s.kind for s in SOURCES} | {"risk_config", "reconciliation"}))


def _bound(source: Source, cursor: Cursor) -> tuple[str, tuple[object, ...]]:
    """Baris sumber ini yang urut SETELAH cursor gabungan `(at, kind, rowid)` (menurun)."""
    if cursor is None:
        return "", ()
    at, kind, rowid = cursor
    if source.kind < kind:
        return f" AND {source.at} <= ?", (at,)
    if source.kind > kind:
        return f" AND {source.at} < ?", (at,)
    return f" AND ({source.at}, {source.rowid}) < (?, ?)", (at, rowid)


type Entry = tuple[str, str, int, Json]


def _read(conn: sqlite3.Connection, source: Source, cursor: Cursor, limit: int) -> list[Entry]:
    clause, extra = _bound(source, cursor)
    rows = conn.execute(source.sql.format(bound=clause), (*source.params, *extra, limit + 1))
    return [(str(r[0]), source.kind, int(r[1]), source.build(r)) for r in rows.fetchall()]


def _after(cursor: Cursor, key: tuple[str, str, int]) -> bool:
    return cursor is None or key < cursor


def _upper(kind: str, cursor: Cursor) -> tuple[str, int]:
    """Batas atas eksklusif `(at, rowid)` sumber `kind` relatif ke cursor gabungan."""
    if cursor is None:
        return "\uffff", 0
    at, cursor_kind, rowid = cursor
    if kind < cursor_kind:
        return at, audit_scan.MAX_ROWID
    if kind > cursor_kind:
        return at, 0
    return at, rowid


def _reconciliations(conn: sqlite3.Connection, cursor: Cursor, limit: int) -> list[Entry]:
    rows = audit_scan.episode_rows(conn, _upper("reconciliation", cursor), limit + 1)
    return [(str(r[0]), "reconciliation", int(str(r[1])), _reconciliation(r)) for r in rows]


def _configs(ctx: ProfileContext, cursor: Cursor) -> list[Entry]:
    entries: list[Entry] = []
    for config_hash, first_at, rowid in audit_scan.config_first_seen(
        ctx.conn, str(ctx.paths.trades_db)
    ):
        key = (first_at, "risk_config", rowid)
        if _after(cursor, key):
            fields = {"config_hash": config_hash}
            item = _item("risk_config", "risk_config_first_seen", "system",
                         ("risk_config", config_hash), fields=fields)  # fmt: skip
            entries.append((*key, item))
    return entries


def _collect(
    ctx: ProfileContext, kinds: Sequence[str], cursor: Cursor, limit: int
) -> tuple[list[Entry], bool]:
    entries: list[Entry] = []
    for source in SOURCES:
        if source.db == "trades" and source.kind in kinds:
            entries.extend(_read(ctx.conn, source, cursor, limit))
    if "reconciliation" in kinds:
        entries.extend(_reconciliations(ctx.conn, cursor, limit))
    if "risk_config" in kinds:
        entries.extend(_configs(ctx, cursor))
    state = [s for s in SOURCES if s.db == "state" and s.kind in kinds]
    available = ctx.paths.state_db.is_file()
    if available and state:
        try:
            with open_db(ctx.paths.state_db, "state", ctx.timeout_s) as conn:
                for source in state:
                    entries.extend(_read(conn, source, cursor, limit))
        except ApiError:
            available = False  # state.db belum dimigrasi/terkunci: jenis trades tetap tampil
    return entries, available


def _cursor(scope: str, raw: str | None) -> Cursor:
    if raw is None:
        return None
    at, kind, rowid = decode_cursor(scope, raw, shape="ssi")
    return str(at), str(kind), int(rowid)


def audit(ctx: ProfileContext) -> Result:
    kind = ctx.query.get("kind")
    if kind is not None:
        kind = ctx.query.choice("kind", KINDS, "")
    scope = f"audit:{kind or ''}"
    limit = ctx.query.limit()
    cursor = _cursor(scope, ctx.query.get("cursor"))
    entries, available = _collect(ctx, (kind,) if kind else KINDS, cursor, limit)
    entries.sort(key=lambda e: e[:3], reverse=True)
    page = entries[:limit]
    more = len(entries) > limit and bool(page)
    items = [{"at": iso(e[0]), "profile": ctx.name, **e[3]} for e in page]
    meta: dict[str, object] = {
        "limit": limit,
        "next_cursor": encode_cursor(scope, page[-1][:3]) if more else None,
        "kinds": list(KINDS),
        "state_available": available,
    }
    return [_ordered(i) for i in items], meta


_ORDER = (
    "id",
    "at",
    "kind",
    "summary_code",
    "actor",
    "profile",
    "venue",
    "symbol",
    "ref",
    "fields",
)


def _ordered(item: Json) -> Json:
    return {k: item[k] for k in _ORDER}
