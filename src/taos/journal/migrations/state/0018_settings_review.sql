-- Review U4/U5 (B61): jenis audit dan status baru. SQLite tidak bisa mengubah CHECK, jadi kedua
-- tabel dibangun ulang (isi disalin apa adanya; tidak ada FK yang menunjuk ke sini).
--   settings_staged_stale    : pelonggaran jatuh tempo, tetapi nilai di berkas bukan lagi nilai
--                              `old` saat ditunda (operator mengubahnya) -> tidak ditulis (M1).
--   config_rollback_skipped  : berkas tidak bisa start, tetapi tidak ada kandidat pemulihan yang
--                              bisa start tanpa melonggarkan / mengembalikan rahasia (M3).
CREATE TABLE settings_changes_new (
    id               TEXT PRIMARY KEY,
    kind             TEXT NOT NULL CHECK (kind IN (
                         'settings_applied', 'settings_staged', 'settings_staged_applied',
                         'settings_staged_cancelled', 'settings_staged_failed',
                         'settings_staged_stale', 'secret_set', 'secret_unset', 'daemon_restart',
                         'config_rolled_back', 'config_rollback_skipped')),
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
INSERT INTO settings_changes_new SELECT id, kind, action_id, login, paths, secret, old_file_hash,
    new_file_hash, old_config_hash, new_config_hash, backup, diff, detail, created_at
    FROM settings_changes;
DROP TABLE settings_changes;
ALTER TABLE settings_changes_new RENAME TO settings_changes;
CREATE INDEX idx_settings_changes_created ON settings_changes (created_at);
CREATE INDEX idx_settings_changes_secret ON settings_changes (secret, created_at)
    WHERE secret IS NOT NULL;

CREATE TABLE settings_staged_new (
    id           TEXT PRIMARY KEY,
    path         TEXT NOT NULL,
    op           TEXT NOT NULL CHECK (op IN ('set', 'allowlist_add')),
    value        TEXT NOT NULL,
    old          TEXT,
    login        TEXT,
    action_id    TEXT,
    status       TEXT NOT NULL CHECK (status IN ('pending', 'applied', 'cancelled', 'superseded',
                                                 'failed', 'stale')),
    created_at   TEXT NOT NULL,
    due_at       TEXT NOT NULL,
    finished_at  TEXT,
    detail       TEXT
) STRICT;
INSERT INTO settings_staged_new SELECT id, path, op, value, old, login, action_id, status,
    created_at, due_at, finished_at, detail FROM settings_staged;
DROP TABLE settings_staged;
ALTER TABLE settings_staged_new RENAME TO settings_staged;
CREATE UNIQUE INDEX idx_settings_staged_pending ON settings_staged (path) WHERE status = 'pending';
CREATE INDEX idx_settings_staged_due ON settings_staged (status, due_at);
