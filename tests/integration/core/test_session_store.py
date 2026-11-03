import json
import sqlite3
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from taos.core.session_store import SessionNotFoundError, SessionStore
from taos.journal import db
from taos.llm.types import Message, ToolCall, Usage

PROMPT = "You are TAOS.\nRules: ..."


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SessionStore]:
    opened = SessionStore.open(tmp_path / "state.db")
    yield opened
    opened.close()


def _session(store: SessionStore) -> str:
    return store.create_session(
        profile="demo", model="claude-sonnet-5-5", system_prompt=PROMPT, toolsets=("debug",)
    ).id


def _assistant_with_calls(*ids: str) -> Message:
    calls = tuple(ToolCall(id=i, name="echo", arguments={"text": i}) for i in ids)
    return Message(role="assistant", content="calling", tool_calls=calls)


def test_create_session_stores_prompt_and_hash(store: SessionStore) -> None:
    record = store.create_session(
        profile="demo", model="m", system_prompt=PROMPT, toolsets=("debug", "market")
    )

    loaded = store.get_session(record.id)
    assert loaded.system_prompt == PROMPT
    assert loaded.system_prompt_sha256 == record.system_prompt_sha256
    assert len(record.system_prompt_sha256) == 64
    assert loaded.toolsets == ("debug", "market")
    assert loaded.status == "active"
    assert loaded.profile == "demo"


def test_unknown_session_is_an_error(store: SessionStore) -> None:
    with pytest.raises(SessionNotFoundError, match="nope"):
        store.get_session("nope")


def test_messages_round_trip_in_order(store: SessionStore) -> None:
    session_id = _session(store)
    history = [
        Message(role="user", content="hi"),
        _assistant_with_calls("c1"),
        Message(role="tool", content='{"ok": false}', tool_call_id="c1", is_error=True),
        Message(role="assistant", content="done"),
    ]

    store.append_message(session_id, history[0])
    store.record_tool_intents(session_id, history[1])
    store.mark_tool_running(session_id, "c1")
    store.finish_tool_call(session_id, "c1", "failed", history[2])
    store.append_message(session_id, history[3])

    assert store.load_messages(session_id) == tuple(history)
    seqs = [row[0] for row in store.connection.execute("SELECT seq FROM messages ORDER BY seq")]
    assert seqs == [1, 2, 3, 4]


def test_tool_intents_are_persisted_before_execution(store: SessionStore) -> None:
    session_id = _session(store)

    store.record_tool_intents(session_id, _assistant_with_calls("c1", "c2"))

    rows = store.connection.execute(
        "SELECT id, name, arguments_json, status FROM tool_calls ORDER BY id"
    ).fetchall()
    assert rows == [
        ("c1", "echo", json.dumps({"text": "c1"}), "pending"),
        ("c2", "echo", json.dumps({"text": "c2"}), "pending"),
    ]


def test_record_tool_intents_is_atomic(store: SessionStore) -> None:
    session_id = _session(store)
    store.record_tool_intents(session_id, _assistant_with_calls("c1"))

    # id duplikat dalam sesi yang sama membuat transaksi kedua gagal seluruhnya.
    with pytest.raises(sqlite3.IntegrityError):
        store.record_tool_intents(session_id, _assistant_with_calls("c2", "c1"))

    assert len(store.load_messages(session_id)) == 1
    count = store.connection.execute("SELECT COUNT(*) FROM tool_calls").fetchone()[0]
    assert count == 1


def test_record_tool_intents_requires_tool_calls(store: SessionStore) -> None:
    with pytest.raises(ValueError, match="tool calls"):
        store.record_tool_intents(_session(store), Message(role="assistant", content="x"))


def test_tool_call_lifecycle(store: SessionStore) -> None:
    session_id = _session(store)
    store.record_tool_intents(session_id, _assistant_with_calls("c1"))

    store.mark_tool_running(session_id, "c1")
    assert store.tool_call_status(session_id, "c1") == "running"

    store.finish_tool_call(
        session_id, "c1", "succeeded", Message(role="tool", content="{}", tool_call_id="c1")
    )
    assert store.tool_call_status(session_id, "c1") == "succeeded"


def test_finish_requires_matching_tool_message(store: SessionStore) -> None:
    session_id = _session(store)
    store.record_tool_intents(session_id, _assistant_with_calls("c1"))

    with pytest.raises(ValueError, match="c1"):
        store.finish_tool_call(
            session_id, "c1", "succeeded", Message(role="tool", content="{}", tool_call_id="zz")
        )


def test_usage_updates_session_totals(store: SessionStore) -> None:
    session_id = _session(store)

    store.record_usage(
        session_id, model="m", task="agent", usage=Usage(10, 5, 2, 1),
        cost_usd=Decimal("0.000123"), priced=True,
    )  # fmt: skip
    store.record_usage(
        session_id, model="aux", task="summarize", usage=Usage(1, 1),
        cost_usd=Decimal("0"), priced=False,
    )  # fmt: skip

    record = store.get_session(session_id)
    assert (record.input_tokens, record.output_tokens) == (11, 6)
    assert record.cost_usd == Decimal("0.000123")
    rows = store.connection.execute(
        "SELECT task, priced, cache_read_tokens, cache_write_tokens, cost_usd FROM model_usage"
        " ORDER BY task"
    ).fetchall()
    assert rows == [("agent", 1, 2, 1, "0.000123"), ("summarize", 0, 0, 0, "0")]


def test_end_session(store: SessionStore) -> None:
    session_id = _session(store)

    store.end_session(session_id)

    record = store.get_session(session_id)
    assert record.status == "ended"
    assert record.ended_at is not None


def test_resume_marks_orphaned_tool_calls_without_running_them(store: SessionStore) -> None:
    session_id = _session(store)
    store.append_message(session_id, Message(role="user", content="go"))
    store.record_tool_intents(session_id, _assistant_with_calls("c1", "c2", "c3"))
    store.mark_tool_running(session_id, "c1")
    store.finish_tool_call(
        session_id, "c1", "succeeded", Message(role="tool", content="{}", tool_call_id="c1")
    )
    store.mark_tool_running(session_id, "c2")  # crash di sini: c2 running, c3 pending

    loaded = store.resume_session(session_id)

    assert loaded.recovered_tool_calls == ("c2", "c3")
    assert store.tool_call_status(session_id, "c2") == "interrupted"
    assert store.tool_call_status(session_id, "c3") == "interrupted"
    tail = loaded.messages[-2:]
    assert [m.tool_call_id for m in tail] == ["c2", "c3"]
    assert all(m.is_error and "not re-executed" in m.content for m in tail)
    assert loaded.record.system_prompt == PROMPT


def test_resume_without_orphans_changes_nothing(store: SessionStore) -> None:
    session_id = _session(store)
    store.append_message(session_id, Message(role="user", content="hi"))

    loaded = store.resume_session(session_id)

    assert loaded.recovered_tool_calls == ()
    assert loaded.messages == (Message(role="user", content="hi"),)


def test_resume_reactivates_session(store: SessionStore) -> None:
    session_id = _session(store)
    store.end_session(session_id, status="interrupted")

    assert store.resume_session(session_id).record.status == "active"


def test_store_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    first = SessionStore.open(path)
    session_id = _session(first)
    first.append_message(session_id, Message(role="user", content="persisted"))
    first.close()

    second = SessionStore.open(path)
    try:
        assert second.load_messages(session_id) == (Message(role="user", content="persisted"),)
    finally:
        second.close()


def test_migration_upgrades_f0b_database(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    conn = db.connect(path)
    db.apply_migrations(conn, db.load_migrations("state")[:1])
    conn.execute("INSERT INTO sessions (id, model, started_at) VALUES ('old', 'm', '2026')")
    conn.execute(
        "INSERT INTO messages (id, session_id, role, content, created_at)"
        " VALUES ('m1', 'old', 'user', 'legacy', '2026')"
    )
    conn.close()

    store = SessionStore.open(path)
    try:
        assert store.get_session("old").status == "active"
        assert db.migration_status(store.connection, "state").is_current
    finally:
        store.close()


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sessions SET status = 'zombie'",
        "UPDATE tool_calls SET status = 'done'",
        "UPDATE tool_calls SET status = 'succeeded', result_message_id = NULL",
    ],
)
def test_constraints(store: SessionStore, sql: str) -> None:
    session_id = _session(store)
    store.record_tool_intents(session_id, _assistant_with_calls("c1"))

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        store.connection.execute(sql)
