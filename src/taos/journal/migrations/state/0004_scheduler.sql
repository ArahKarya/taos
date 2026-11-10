-- F4-5 (#71): jadwal job dan ledger eksekusi (FR-SCH-02).
-- next_run_at dimajukan SEBELUM dispatch; UNIQUE (job, slot) menolak eksekusi ganda untuk slot
-- yang sama, juga setelah restart.
CREATE TABLE scheduler_jobs (
    name        TEXT PRIMARY KEY,
    schedule    TEXT NOT NULL,
    next_run_at TEXT,
    updated_at  TEXT NOT NULL
) STRICT;

CREATE TABLE scheduler_runs (
    id          INTEGER PRIMARY KEY,
    job         TEXT NOT NULL,
    slot        TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('running', 'ok', 'error', 'missed', 'skipped')),
    attempts    INTEGER NOT NULL DEFAULT 1 CHECK (attempts >= 1),
    detail      TEXT NOT NULL DEFAULT '',
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE (job, slot)
) STRICT;
CREATE INDEX idx_scheduler_runs_job ON scheduler_runs (job, slot);

-- Mode monitor (FR-SCH-03): hash data terakhir dan baseline saat agent terakhir dibangunkan.
CREATE TABLE monitor_state (
    name          TEXT PRIMARY KEY,
    data_hash     TEXT NOT NULL,
    baseline_json TEXT NOT NULL,
    updated_at    TEXT NOT NULL
) STRICT;
