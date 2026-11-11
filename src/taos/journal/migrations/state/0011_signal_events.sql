-- B52: hasil klasifikasi sumber sinyal `event` (model aux atas feed riset rss/calendar).
-- Hanya skema sempit hasil validasi kode yang disimpan, plus asal (URL/judul terpotong) dan
-- biaya; teks feed mentah tidak. Biaya juga dicatat di llm_costs trades.db dengan strategy_id
-- (FR-EVAL-03). Waktu ISO-8601 UTC; confidence dan cost_usd sebagai TEXT Decimal.
-- spec_hash = sidik jari sources/topic/role/ttl: spesifikasi yang berubah tidak memakai event
-- lama.
CREATE TABLE signal_events (
    id            TEXT PRIMARY KEY,
    strategy      TEXT NOT NULL,
    strategy_id   TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    spec_hash     TEXT NOT NULL,
    bias          TEXT NOT NULL CHECK (bias IN ('bullish', 'bearish', 'neutral')),
    confidence    TEXT NOT NULL,
    source_ids    TEXT NOT NULL,
    sources       TEXT NOT NULL,
    model         TEXT NOT NULL,
    cost_usd      TEXT NOT NULL,
    classified_at TEXT NOT NULL,
    expires_at    TEXT NOT NULL CHECK (expires_at > classified_at)
) STRICT;
CREATE INDEX idx_signal_events_lookup
    ON signal_events (strategy, symbol, spec_hash, classified_at);

-- Setiap percobaan klasifikasi (juga yang gagal, ditolak, atau tanpa item feed) dicatat SEBELUM
-- model dipanggil: jeda `refresh_minutes` tetap berlaku setelah restart, jadi loop restart tidak
-- membakar budget LLM.
CREATE TABLE signal_event_attempts (
    id           TEXT PRIMARY KEY,
    strategy     TEXT NOT NULL,
    symbol       TEXT NOT NULL,
    spec_hash    TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    outcome      TEXT NOT NULL CHECK (outcome IN ('started', 'ok', 'rejected', 'empty', 'failed'))
) STRICT;
CREATE INDEX idx_signal_event_attempts_lookup
    ON signal_event_attempts (strategy, symbol, spec_hash, attempted_at);
