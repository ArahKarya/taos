-- U4a (B61): setelan & kunci dari web. Ditulis HANYA oleh daemon / guard start, dibaca dashboard.

-- Jejak audit `settings_change`: satu baris per penulisan config/.env, penundaan, pembatalan,
-- restart, atau rollback otomatis. Tidak pernah memuat nilai rahasia (hanya nama).
CREATE TABLE settings_changes (
    id               TEXT PRIMARY KEY,
    kind             TEXT NOT NULL CHECK (kind IN (
                         'settings_applied', 'settings_staged', 'settings_staged_applied',
                         'settings_staged_cancelled', 'settings_staged_failed', 'secret_set',
                         'secret_unset', 'daemon_restart', 'config_rolled_back')),
    action_id        TEXT,
    login            TEXT,
    paths            TEXT NOT NULL DEFAULT '[]',
    secret           TEXT,
    old_file_hash    TEXT,
    new_file_hash    TEXT,
    old_config_hash  TEXT,
    new_config_hash  TEXT,
    backup           TEXT,
    diff             TEXT,
    detail           TEXT,
    created_at       TEXT NOT NULL
) STRICT;
CREATE INDEX idx_settings_changes_created ON settings_changes (created_at);
CREATE INDEX idx_settings_changes_secret ON settings_changes (secret, created_at)
    WHERE secret IS NOT NULL;

-- Pelonggaran yang ditunda di live/live_micro: target absolut per path, satu `pending` per path.
CREATE TABLE settings_staged (
    id           TEXT PRIMARY KEY,
    path         TEXT NOT NULL,
    op           TEXT NOT NULL CHECK (op IN ('set', 'allowlist_add')),
    value        TEXT NOT NULL,
    old          TEXT,
    login        TEXT,
    action_id    TEXT,
    status       TEXT NOT NULL CHECK (status IN ('pending', 'applied', 'cancelled', 'superseded',
                                                 'failed')),
    created_at   TEXT NOT NULL,
    due_at       TEXT NOT NULL,
    finished_at  TEXT,
    detail       TEXT
) STRICT;
CREATE UNIQUE INDEX idx_settings_staged_pending ON settings_staged (path) WHERE status = 'pending';
CREATE INDEX idx_settings_staged_due ON settings_staged (status, due_at);
