-- Q1 (B64): setiap konfigurasi strategi yang pernah di-backtest. Append-only; dipakai untuk
-- mengoreksi p "edge vs acak" (makin banyak dicoba, makin besar peluang menang karena kebetulan).
-- Ditulis CLI `taos backtest` dan daemon (job web); anak job web tidak pernah menulis.
CREATE TABLE strategy_trials (
    id         TEXT PRIMARY KEY,
    strategy   TEXT NOT NULL,
    spec_sha   TEXT NOT NULL,
    grid_key   TEXT NOT NULL,
    configs    INTEGER NOT NULL CHECK (configs >= 1),
    kind       TEXT NOT NULL CHECK (kind IN ('run', 'sweep', 'walkforward')),
    source     TEXT NOT NULL CHECK (source IN ('cli', 'web')),
    period     TEXT NOT NULL,
    at         TEXT NOT NULL
) STRICT;
CREATE INDEX idx_strategy_trials_strategy ON strategy_trials (strategy);
