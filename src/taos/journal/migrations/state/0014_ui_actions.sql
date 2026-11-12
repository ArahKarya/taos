-- U3 (B60): aksi tulis web. Ditulis HANYA oleh daemon (`taos run`), dibaca dashboard `mode=ro`.

-- Satu baris per aksi web (dieksekusi atau ditolak) = jejak audit `web_action`.
-- `idem_key` NULL untuk penolakan yang dicatat dashboard (tanpa eksekusi); untuk aksi yang
-- sampai ke eksekutor, (login, idem_key) unik = idempotensi lintas restart.
CREATE TABLE ui_actions (
    id           TEXT PRIMARY KEY,
    action       TEXT NOT NULL,
    login        TEXT,
    node         TEXT,
    node_id      TEXT,
    peer         TEXT,
    idem_key     TEXT,
    fingerprint  TEXT,
    status       TEXT NOT NULL CHECK (status IN ('pending', 'done', 'accepted', 'refused', 'failed')),
    result_code  TEXT,
    result       TEXT,
    detail       TEXT,
    -- Penolakan: siapa yang memutuskan (`dashboard` lewat ui.refusal, atau `daemon`); NULL untuk
    -- aksi yang dieksekusi. Anggaran audit dihitung per (origin, peer, login), bukan global.
    origin       TEXT CHECK (origin IS NULL OR origin IN ('dashboard', 'daemon')),
    -- Baris agregat "N penolakan disembunyikan" (satu per kunci per jam): jumlahnya.
    suppressed   INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    finished_at  TEXT
) STRICT;
CREATE INDEX idx_ui_actions_refusals ON ui_actions (origin, peer, login, created_at)
    WHERE idem_key IS NULL;
CREATE UNIQUE INDEX idx_ui_actions_idem ON ui_actions (login, idem_key) WHERE idem_key IS NOT NULL;
CREATE INDEX idx_ui_actions_created ON ui_actions (created_at);
CREATE INDEX idx_ui_actions_action_created ON ui_actions (action, created_at);

-- Job backtest di latar (maks. satu berjalan per profil); hasil JSON CLI disimpan (<= 256 KiB).
CREATE TABLE backtest_jobs (
    id           TEXT PRIMARY KEY,
    strategy     TEXT NOT NULL,
    mode         TEXT NOT NULL CHECK (mode IN ('run', 'walkforward')),
    params       TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled',
                                                 'timeout', 'interrupted')),
    requested_by TEXT,
    node         TEXT,
    action_id    TEXT,
    created_at   TEXT NOT NULL,
    started_at   TEXT,
    finished_at  TEXT,
    exit_code    INTEGER,
    summary      TEXT,
    result       TEXT,
    error        TEXT
) STRICT;
CREATE INDEX idx_backtest_jobs_created ON backtest_jobs (created_at);
CREATE INDEX idx_backtest_jobs_strategy_created ON backtest_jobs (strategy, created_at);

-- Giliran chat operator dari web (desk agent yang sama dengan Telegram), identitas per giliran.
CREATE TABLE web_chat_turns (
    id           TEXT PRIMARY KEY,
    login        TEXT NOT NULL,
    node         TEXT,
    action_id    TEXT,
    session_id   TEXT,
    prompt       TEXT NOT NULL,
    reply        TEXT,
    status       TEXT NOT NULL CHECK (status IN ('pending', 'done', 'failed')),
    created_at   TEXT NOT NULL,
    finished_at  TEXT
) STRICT;
CREATE INDEX idx_web_chat_turns_login_created ON web_chat_turns (login, created_at);
