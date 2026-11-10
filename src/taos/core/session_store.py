"""`SessionStore`: satu-satunya penulis `state.db` di proses (sesi, pesan, tool call, usage).

Setiap operasi yang menyentuh lebih dari satu baris berjalan dalam satu transaksi
`BEGIN IMMEDIATE`, sehingga crash tidak pernah meninggalkan baris setengah jadi.
"""

import hashlib
import json
import sqlite3
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal, cast

from taos.journal import db
from taos.journal.decimal_codec import from_db, to_db
from taos.llm.types import Message, Role, ToolCall, Usage
from taos.tools.results import error_result

SessionStatus = Literal["active", "ended", "interrupted"]
FinalToolStatus = Literal["succeeded", "failed", "blocked", "interrupted"]
ORPHAN_ERROR = (
    "interrupted: the process stopped before this tool call finished; it was not re-executed. "
    "Check the real state before trying again."
)


class SessionNotFoundError(LookupError):
    pass


@dataclass(frozen=True)
class SessionRecord:
    id: str
    profile: str
    model: str
    system_prompt: str
    system_prompt_sha256: str
    toolsets: tuple[str, ...]
    status: str
    started_at: str
    ended_at: str | None
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal


@dataclass(frozen=True)
class LoadedSession:
    record: SessionRecord
    messages: tuple[Message, ...]
    recovered_tool_calls: tuple[str, ...]


def prompt_sha256(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _new_id() -> str:
    return uuid.uuid4().hex


class SessionStore:
    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        clock: Callable[[], str] = _now,
        id_factory: Callable[[], str] = _new_id,
    ) -> None:
        self.connection = connection
        self._clock = clock
        self._new_id = id_factory

    @classmethod
    def open(cls, path: Path) -> "SessionStore":
        return cls(db.open_database(path, "state"))

    def close(self) -> None:
        self.connection.close()

    @contextmanager
    def _tx(self) -> Generator[sqlite3.Connection]:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        self.connection.execute("COMMIT")

    # --- sesi ------------------------------------------------------------------------------

    def create_session(  # noqa: PLR0913 - semua keyword-only, mencerminkan kolom sesi
        self,
        *,
        profile: str,
        model: str,
        system_prompt: str,
        toolsets: tuple[str, ...],
        origin: str = "operator",
        strategy_id: str | None = None,
    ) -> SessionRecord:
        session_id = self._new_id()
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO sessions (id, model, strategy_id, origin, started_at, profile,"
                " system_prompt, system_prompt_sha256, toolsets_json, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')",
                (
                    session_id,
                    model,
                    strategy_id,
                    origin,
                    self._clock(),
                    profile,
                    system_prompt,
                    prompt_sha256(system_prompt),
                    json.dumps(list(toolsets)),
                ),
            )
        return self.get_session(session_id)

    def get_session(self, session_id: str) -> SessionRecord:
        row = self.connection.execute(
            "SELECT id, profile, model, system_prompt, system_prompt_sha256, toolsets_json,"
            " status, started_at, ended_at, input_tokens, output_tokens, cost_usd"
            " FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            raise SessionNotFoundError(f"session {session_id!r} not found")
        return SessionRecord(
            id=row[0],
            profile=row[1],
            model=row[2],
            system_prompt=row[3],
            system_prompt_sha256=row[4],
            toolsets=tuple(cast("list[str]", json.loads(row[5]))),
            status=row[6],
            started_at=row[7],
            ended_at=row[8],
            input_tokens=row[9],
            output_tokens=row[10],
            cost_usd=from_db(row[11]),
        )

    def end_session(self, session_id: str, status: SessionStatus = "ended") -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE sessions SET status = ?, ended_at = ? WHERE id = ?",
                (status, self._clock(), session_id),
            )

    # --- pesan dan tool call ---------------------------------------------------------------

    def append_message(self, session_id: str, message: Message) -> str:
        with self._tx() as conn:
            return self._insert_message(conn, session_id, message)

    def record_tool_intents(self, session_id: str, message: Message) -> str:
        """Simpan pesan assistant + semua tool call-nya (`pending`) dalam satu transaksi."""
        if not message.tool_calls:
            raise ValueError("record_tool_intents needs an assistant message with tool calls")
        with self._tx() as conn:
            message_id = self._insert_message(conn, session_id, message)
            now = self._clock()
            conn.executemany(
                "INSERT INTO tool_calls (id, session_id, message_id, name, arguments_json,"
                " status, created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                [
                    (c.id, session_id, message_id, c.name, json.dumps(dict(c.arguments)), now)
                    for c in message.tool_calls
                ],
            )
        return message_id

    def mark_tool_running(self, session_id: str, call_id: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE tool_calls SET status = 'running', started_at = ?"
                " WHERE session_id = ? AND id = ?",
                (self._clock(), session_id, call_id),
            )

    def finish_tool_call(
        self, session_id: str, call_id: str, status: FinalToolStatus, result: Message
    ) -> str:
        if result.role != "tool" or result.tool_call_id != call_id:
            raise ValueError(f"result must be a tool message for call {call_id!r}")
        with self._tx() as conn:
            return self._finish(conn, session_id, call_id, status, result)

    def tool_call_status(self, session_id: str, call_id: str) -> str:
        row = self.connection.execute(
            "SELECT status FROM tool_calls WHERE session_id = ? AND id = ?", (session_id, call_id)
        ).fetchone()
        if row is None:
            raise LookupError(f"tool call {call_id!r} not found in session {session_id!r}")
        return str(row[0])

    def load_messages(self, session_id: str) -> tuple[Message, ...]:
        return tuple(message for _seq, message in self.load_message_rows(session_id))

    def load_message_rows(self, session_id: str) -> list[tuple[int, Message]]:
        """Pesan aktif (belum dikompres) dengan seq-nya; ringkasan kompresi paling depan."""
        rows = self.connection.execute(
            "SELECT seq, role, content, tool_calls_json, tool_call_id, is_error FROM messages"
            " WHERE session_id = ? AND compacted = 0"
            " ORDER BY is_summary DESC, seq, created_at, rowid",
            (session_id,),
        ).fetchall()
        return [(int(row[0] or 0), _row_to_message(row[1:])) for row in rows]

    def compact(self, session_id: str, before_seq: int, summary: str) -> None:
        """FR-CORE-08: pesan aktif dengan seq < `before_seq` (termasuk ringkasan lama) diganti
        satu pesan ringkasan. Pesan lama tetap tersimpan untuk audit."""
        with self._tx() as conn:
            conn.execute(
                "UPDATE messages SET compacted = 1 WHERE session_id = ? AND compacted = 0"
                " AND (seq < ? OR is_summary = 1)",
                (session_id, before_seq),
            )
            message_id = self._insert_message(
                conn, session_id, Message(role="user", content=summary)
            )
            conn.execute("UPDATE messages SET is_summary = 1 WHERE id = ?", (message_id,))

    # --- usage -----------------------------------------------------------------------------

    def record_usage(  # noqa: PLR0913 - semua keyword-only, mencerminkan kolom model_usage
        self,
        session_id: str,
        *,
        model: str,
        task: str,
        usage: Usage,
        cost_usd: Decimal,
        priced: bool,
    ) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO model_usage (id, session_id, model, task, input_tokens,"
                " output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, priced, at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self._new_id(),
                    session_id,
                    model,
                    task,
                    usage.input_tokens,
                    usage.output_tokens,
                    usage.cache_read_tokens,
                    usage.cache_write_tokens,
                    to_db(cost_usd),
                    int(priced),
                    self._clock(),
                ),
            )
            (current,) = conn.execute(
                "SELECT cost_usd FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            conn.execute(
                "UPDATE sessions SET input_tokens = input_tokens + ?,"
                " output_tokens = output_tokens + ?, cost_usd = ? WHERE id = ?",
                (
                    usage.input_tokens,
                    usage.output_tokens,
                    to_db(from_db(current) + cost_usd),
                    session_id,
                ),
            )

    # --- resume ----------------------------------------------------------------------------

    def resume_session(self, session_id: str) -> LoadedSession:
        """Muat sesi; tool call yatim (pending/running) ditutup sebagai `interrupted`."""
        self.get_session(session_id)
        with self._tx() as conn:
            orphans = [
                str(row[0])
                for row in conn.execute(
                    "SELECT tool_calls.id FROM tool_calls JOIN messages"
                    " ON messages.id = tool_calls.message_id"
                    " WHERE tool_calls.session_id = ? AND tool_calls.status IN"
                    " ('pending', 'running') ORDER BY messages.seq, tool_calls.rowid",
                    (session_id,),
                )
            ]
            for call_id in orphans:
                result = Message(
                    role="tool",
                    content=error_result(ORPHAN_ERROR),
                    tool_call_id=call_id,
                    is_error=True,
                )
                self._finish(conn, session_id, call_id, "interrupted", result)
            conn.execute(
                "UPDATE sessions SET status = 'active', ended_at = NULL WHERE id = ?",
                (session_id,),
            )
        return LoadedSession(
            record=self.get_session(session_id),
            messages=self.load_messages(session_id),
            recovered_tool_calls=tuple(orphans),
        )

    # --- internal --------------------------------------------------------------------------

    def _insert_message(self, conn: sqlite3.Connection, session_id: str, message: Message) -> str:
        message_id = self._new_id()
        (seq,) = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE session_id = ?", (session_id,)
        ).fetchone()
        calls = (
            json.dumps([_call_to_json(c) for c in message.tool_calls])
            if message.tool_calls
            else None
        )
        conn.execute(
            "INSERT INTO messages (id, session_id, role, content, tool_calls_json, tool_call_id,"
            " is_error, created_at, seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                message_id,
                session_id,
                message.role,
                message.content,
                calls,
                message.tool_call_id,
                int(message.is_error),
                self._clock(),
                seq,
            ),
        )
        return message_id

    def _finish(
        self,
        conn: sqlite3.Connection,
        session_id: str,
        call_id: str,
        status: FinalToolStatus,
        result: Message,
    ) -> str:
        message_id = self._insert_message(conn, session_id, result)
        updated = conn.execute(
            "UPDATE tool_calls SET status = ?, result_message_id = ?, finished_at = ?"
            " WHERE session_id = ? AND id = ?",
            (status, message_id, self._clock(), session_id, call_id),
        ).rowcount
        if updated != 1:
            raise LookupError(f"tool call {call_id!r} not found in session {session_id!r}")
        return message_id


def _call_to_json(call: ToolCall) -> dict[str, object]:
    return {
        "id": call.id,
        "name": call.name,
        "arguments": dict(call.arguments),
        "parse_error": call.parse_error,
    }


def _row_to_message(row: tuple[str, str, str | None, str | None, int]) -> Message:
    role, content, calls_json, tool_call_id, is_error = row
    calls: tuple[ToolCall, ...] = ()
    if calls_json:
        raw = cast("list[dict[str, object]]", json.loads(calls_json))
        calls = tuple(
            ToolCall(
                id=str(item["id"]),
                name=str(item["name"]),
                arguments=cast("dict[str, object]", item.get("arguments") or {}),
                parse_error=cast("str | None", item.get("parse_error")),
            )
            for item in raw
        )
    return Message(
        role=cast("Role", role),
        content=content,
        tool_calls=calls,
        tool_call_id=tool_call_id,
        is_error=bool(is_error),
    )
