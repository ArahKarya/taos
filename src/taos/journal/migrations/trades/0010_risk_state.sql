-- NFR-02: state risiko OMS yang tidak boleh hilang saat restart. Satu baris per (venue, kunci):
-- cooldown_until  -> {"until": ISO-8601}      batas cooldown transient (PRD 8.3), jam dinding
-- policy_rejections -> {"events": [ISO, ...]} penolakan policy dalam jendela pemutus sirkuit
-- venue_errors    -> {"streak": n}            error kritis beruntun dari venue itu
CREATE TABLE IF NOT EXISTS risk_state (
    scope      TEXT NOT NULL,
    key        TEXT NOT NULL CHECK (key IN ('cooldown_until', 'policy_rejections', 'venue_errors')),
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (scope, key)
) STRICT;

-- PRD 8.3 butir 4 mencari awal episode mismatch per venue di tabel ini tiap putaran rekonsiliasi.
CREATE INDEX IF NOT EXISTS idx_reconciliations_venue_at ON reconciliations (venue, at);
