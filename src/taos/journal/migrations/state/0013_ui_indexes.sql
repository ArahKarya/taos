-- U2 (B59): indeks untuk daftar control room di state.db (keyset, terbaru dulu, LIMIT kecil).
-- Hanya indeks: data tidak berubah.
CREATE INDEX IF NOT EXISTS idx_signal_events_classified ON signal_events (classified_at);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions (started_at);
CREATE INDEX IF NOT EXISTS idx_sessions_origin_started ON sessions (origin, started_at);
