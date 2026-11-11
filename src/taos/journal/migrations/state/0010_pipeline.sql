-- F8 (B49, PRD P15): papan pipeline multi-agent. Papan hanya menghasilkan analisis/usulan;
-- tidak ada kolom order. Waktu disimpan ISO-8601 UTC dengan mikrodetik (urut sebagai teks).
CREATE TABLE pipeline_runs (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    -- 'cli:<waktu>' atau 'schedule:<slot>'; UNIQUE membuat pembuatan terjadwal idempoten.
    trigger     TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('running', 'done', 'failed', 'cancelled')),
    created_at  TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE (name, trigger)
) STRICT;
CREATE INDEX idx_pipeline_runs_created ON pipeline_runs (created_at);

CREATE TABLE pipeline_tasks (
    id              TEXT PRIMARY KEY,
    run_id          TEXT NOT NULL REFERENCES pipeline_runs (id),
    key             TEXT NOT NULL,
    kind            TEXT NOT NULL,
    payload         TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('pending', 'ready', 'claimed', 'done',
                                                    'failed', 'cancelled', 'blocked')),
    attempts        INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts    INTEGER NOT NULL CHECK (max_attempts >= 1),
    -- 1 = boleh jalan bila sebagian dependensi gagal (minimal satu selesai), mis. sintesis.
    tolerate_failed INTEGER NOT NULL DEFAULT 0 CHECK (tolerate_failed IN (0, 1)),
    claimed_by      TEXT,
    lease_token     TEXT,
    lease_until     TEXT,
    not_before      TEXT,
    result          TEXT,
    error           TEXT NOT NULL DEFAULT '',
    notified_at     TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    finished_at     TEXT,
    UNIQUE (run_id, key)
) STRICT;
CREATE INDEX idx_pipeline_tasks_ready ON pipeline_tasks (status, kind, not_before);
CREATE INDEX idx_pipeline_tasks_run ON pipeline_tasks (run_id);

CREATE TABLE pipeline_edges (
    task_id    TEXT NOT NULL REFERENCES pipeline_tasks (id),
    depends_on TEXT NOT NULL REFERENCES pipeline_tasks (id),
    PRIMARY KEY (task_id, depends_on),
    CHECK (task_id <> depends_on)
) STRICT;
CREATE INDEX idx_pipeline_edges_dep ON pipeline_edges (depends_on);

-- Pemutus sirkuit per jenis tugas: N kegagalan beruntun dalam jendela -> open selama cooldown.
CREATE TABLE pipeline_breakers (
    kind         TEXT PRIMARY KEY,
    state        TEXT NOT NULL CHECK (state IN ('closed', 'open', 'half_open')),
    failures     INTEGER NOT NULL DEFAULT 0 CHECK (failures >= 0),
    window_start TEXT,
    opened_until TEXT,
    -- ID tugas percobaan half-open yang sedang berjalan (hanya ia yang boleh menutup/melepas).
    probe        TEXT,
    updated_at   TEXT NOT NULL
) STRICT;
