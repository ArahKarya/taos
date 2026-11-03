-- F1: persistensi sesi agent (docs/specs/F1-agent-core.md § F1-4).
-- Kolom baru memakai DEFAULT agar DB F0-B yang sudah berisi tetap bisa dimigrasi.

ALTER TABLE sessions ADD COLUMN profile TEXT NOT NULL DEFAULT '';
-- Prompt sistem disimpan utuh agar resume memakai teks yang byte-identik (FR-CORE-07).
ALTER TABLE sessions ADD COLUMN system_prompt TEXT NOT NULL DEFAULT '';
ALTER TABLE sessions ADD COLUMN system_prompt_sha256 TEXT NOT NULL DEFAULT '';
ALTER TABLE sessions ADD COLUMN toolsets_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE sessions ADD COLUMN status TEXT NOT NULL DEFAULT 'active'
    CHECK (status IN ('active', 'ended', 'interrupted'));

-- Urutan pesan tidak boleh bergantung pada jam (dua pesan bisa ber-timestamp sama).
ALTER TABLE messages ADD COLUMN seq INTEGER CHECK (seq IS NULL OR seq >= 1);
ALTER TABLE messages ADD COLUMN is_error INTEGER NOT NULL DEFAULT 0 CHECK (is_error IN (0, 1));
CREATE UNIQUE INDEX ux_messages_session_seq ON messages (session_id, seq);

ALTER TABLE model_usage ADD COLUMN priced INTEGER NOT NULL DEFAULT 1 CHECK (priced IN (0, 1));
ALTER TABLE model_usage ADD COLUMN cache_read_tokens INTEGER NOT NULL DEFAULT 0
    CHECK (cache_read_tokens >= 0);
ALTER TABLE model_usage ADD COLUMN cache_write_tokens INTEGER NOT NULL DEFAULT 0
    CHECK (cache_write_tokens >= 0);

-- Niat tool call dicatat SEBELUM dieksekusi (FR-CORE-02). Baris pending/running setelah restart
-- berarti proses mati di tengah; resume menandainya interrupted tanpa menjalankan ulang.
CREATE TABLE tool_calls (
    id                TEXT NOT NULL,
    session_id        TEXT NOT NULL REFERENCES sessions (id),
    message_id        TEXT NOT NULL REFERENCES messages (id),
    name              TEXT NOT NULL,
    arguments_json    TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'pending' CHECK (
        status IN ('pending', 'running', 'succeeded', 'failed', 'blocked', 'interrupted')
    ),
    result_message_id TEXT REFERENCES messages (id),
    created_at        TEXT NOT NULL,
    started_at        TEXT,
    finished_at       TEXT,
    PRIMARY KEY (session_id, id),
    CHECK (status IN ('pending', 'running') OR result_message_id IS NOT NULL)
) STRICT;

CREATE INDEX idx_tool_calls_open ON tool_calls (session_id, status);
