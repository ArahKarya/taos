-- A1 (B66): autopilot strategi. Ditulis HANYA oleh daemon (`taos run`) dan `taos autopilot off`;
-- dashboard membaca `mode=ro`.

-- Satu baris per profil: on (siklus berjalan), off (dimatikan operator / config), halted (pra-syarat
-- kesehatan gagal; menyala lagi hanya oleh operator).
CREATE TABLE autopilot_state (
    profile  TEXT PRIMARY KEY,
    state    TEXT NOT NULL CHECK (state IN ('off', 'on', 'halted')),
    reason   TEXT,
    since    TEXT NOT NULL
) STRICT;

-- Jejak keputusan per siklus: setiap aksi usulan LLM (diterapkan, ditolak validator, gagal di
-- eksekutor), siklus yang dilewati, dan perubahan state. Append-only.
CREATE TABLE autopilot_decisions (
    id           INTEGER PRIMARY KEY,
    cycle_id     TEXT NOT NULL,
    at           TEXT NOT NULL,
    action       TEXT NOT NULL,
    strategy     TEXT,
    params_json  TEXT,
    reason       TEXT,
    verdict      TEXT NOT NULL CHECK (verdict IN ('applied', 'rejected', 'skipped', 'failed')),
    detail       TEXT,
    llm_model    TEXT,
    prompt_sha   TEXT
) STRICT;
CREATE INDEX idx_autopilot_decisions_at ON autopilot_decisions (at);
CREATE INDEX idx_autopilot_decisions_strategy_at ON autopilot_decisions (strategy, at);
CREATE TRIGGER autopilot_decisions_no_update BEFORE UPDATE ON autopilot_decisions BEGIN
    SELECT RAISE(ABORT, 'autopilot_decisions is append-only');
END;
CREATE TRIGGER autopilot_decisions_no_delete BEFORE DELETE ON autopilot_decisions BEGIN
    SELECT RAISE(ABORT, 'autopilot_decisions is append-only');
END;

-- Aksi yang dijalankan autopilot lewat eksekutor web yang sama tercatat di `ui_actions` dengan
-- `source = 'autopilot'` (login `autopilot`); aksi operator tetap `web`.
ALTER TABLE ui_actions ADD COLUMN source TEXT NOT NULL DEFAULT 'web'
    CHECK (source IN ('web', 'autopilot'));
