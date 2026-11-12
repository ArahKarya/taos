-- U4b (B62): riwayat versi SKILL.md yang ditulis/di-stage dari web. Ditulis HANYA oleh daemon,
-- dibaca dashboard `mode=ro`. Maks. 30 baris per strategi (daemon memangkas yang tertua).
-- `staged` = isi untuk strategi active/watch yang BELUM ada di berkas; hanya `strategy-activate`
-- yang menulisnya ke berkas. `baseline` = isi berkas yang ditemukan sebelum tulisan web pertama
-- yang menggantinya (edit dari CLI/shell/agent tetap punya jejak).
CREATE TABLE strategy_versions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    sha256       TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('baseline', 'created', 'saved', 'staged',
                                              'activated', 'archived', 'restored')),
    status       TEXT,
    bytes        INTEGER NOT NULL,
    content      TEXT NOT NULL,
    login        TEXT,
    action_id    TEXT,
    base_sha256  TEXT,
    created_at   TEXT NOT NULL
) STRICT;
CREATE INDEX idx_strategy_versions_name ON strategy_versions (name, id);
CREATE INDEX idx_strategy_versions_created ON strategy_versions (created_at);
