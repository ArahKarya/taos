-- U5 (B63): jejak promosi/demosi mode. Append-only; ditulis daemon (aksi web) dan CLI
-- (`taos profile promote --yes`), dibaca dashboard `mode=ro`. Tidak ada backfill: promosi
-- sebelum U5 memang tidak pernah tercatat.
CREATE TABLE promotion_events (
    id          TEXT PRIMARY KEY,
    event       TEXT NOT NULL CHECK (event IN ('staged', 'cancelled', 'applied', 'demoted',
                                               'refused', 'failed')),
    from_mode   TEXT,
    to_mode     TEXT,
    -- Promosi bertunda: baris `staged` punya id `ps-...`; commit/batal/tolak menunjuk ke sana.
    stage_id    TEXT,
    actor       TEXT NOT NULL,
    source      TEXT NOT NULL CHECK (source IN ('web', 'cli')),
    login       TEXT,
    action_id   TEXT,
    code        TEXT,
    detail      TEXT,
    -- Id item checklist yang tidak lulus (JSON array) saat penolakan.
    failed      TEXT,
    -- Parameter evaluasi stage (JSON: paper_profile, script_profile), dipakai ulang saat commit.
    params      TEXT,
    not_before  TEXT,
    expires_at  TEXT,
    backup      TEXT,
    at          TEXT NOT NULL
) STRICT;
CREATE INDEX idx_promotion_events_at ON promotion_events (at);
CREATE INDEX idx_promotion_events_stage ON promotion_events (stage_id, at);
