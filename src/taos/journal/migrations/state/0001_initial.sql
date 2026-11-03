-- Skema awal state.db: transcript sesi agent (PRD bagian 10, FR-JRN-05).
-- Biaya: teks desimal di kolom ANY + CHECK typeof (alasannya di trades/0001_initial.sql).
-- Waktu: TEXT ISO-8601 UTC.

CREATE TABLE sessions (
    id            TEXT PRIMARY KEY,
    model         TEXT NOT NULL,
    strategy_id   TEXT,
    origin        TEXT NOT NULL DEFAULT 'operator' CHECK (
        origin IN ('operator', 'scheduler', 'gateway', 'webhook', 'subagent')
    ),
    parent_id     TEXT REFERENCES sessions (id),
    input_tokens  INTEGER NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
    output_tokens INTEGER NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
    cost_usd      ANY NOT NULL DEFAULT '0' CHECK ((typeof(cost_usd) = 'text' AND cost_usd GLOB '*[0-9]*' AND cost_usd NOT GLOB '*[^0-9.-]*' AND cost_usd NOT GLOB '?*-*' AND cost_usd NOT GLOB '*.*.*')),
    started_at    TEXT NOT NULL,
    ended_at      TEXT
) STRICT;

CREATE TABLE messages (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL REFERENCES sessions (id),
    role            TEXT NOT NULL CHECK (role IN ('system', 'user', 'assistant', 'tool')),
    content         TEXT NOT NULL DEFAULT '',
    tool_calls_json TEXT,
    tool_call_id    TEXT,
    created_at      TEXT NOT NULL
) STRICT;

CREATE TABLE model_usage (
    id            TEXT PRIMARY KEY,
    session_id    TEXT NOT NULL REFERENCES sessions (id),
    model         TEXT NOT NULL,
    task          TEXT NOT NULL,
    input_tokens  INTEGER NOT NULL CHECK (input_tokens >= 0),
    output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0),
    cost_usd      ANY NOT NULL CHECK ((typeof(cost_usd) = 'text' AND cost_usd GLOB '*[0-9]*' AND cost_usd NOT GLOB '*[^0-9.-]*' AND cost_usd NOT GLOB '?*-*' AND cost_usd NOT GLOB '*.*.*')),
    at            TEXT NOT NULL
) STRICT;

CREATE INDEX idx_messages_session ON messages (session_id, created_at);
CREATE INDEX idx_model_usage_session ON model_usage (session_id);

CREATE VIRTUAL TABLE messages_fts USING fts5 (
    content,
    message_id UNINDEXED,
    session_id UNINDEXED
);

CREATE TRIGGER messages_fts_insert AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts (content, message_id, session_id)
    VALUES (new.content, new.id, new.session_id);
END;
CREATE TRIGGER messages_fts_update AFTER UPDATE OF content ON messages BEGIN
    DELETE FROM messages_fts WHERE message_id = old.id;
    INSERT INTO messages_fts (content, message_id, session_id)
    VALUES (new.content, new.id, new.session_id);
END;
CREATE TRIGGER messages_fts_delete AFTER DELETE ON messages BEGIN
    DELETE FROM messages_fts WHERE message_id = old.id;
END;
