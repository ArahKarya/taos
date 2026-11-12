-- U2 (B59): indeks untuk feed audit control room (keyset, terbaru dulu, LIMIT kecil). Tanpa
-- indeks ini feed audit memindai seluruh tabel yang tumbuh di Pi. Hanya indeks: data tidak berubah.
-- Awal episode mismatch/error rekonsiliasi (hanya status buruk yang dipindai).
CREATE INDEX IF NOT EXISTS idx_reconciliations_status_at ON reconciliations (status, at);
-- Order operator (origin = 'operator') tanpa memindai intent agent.
CREATE INDEX IF NOT EXISTS idx_intents_origin_created ON order_intents (origin, created_at);
-- Kejadian stop guardian menurut waktu.
CREATE INDEX IF NOT EXISTS idx_guardian_events_at ON guardian_events (at);
-- Keputusan pertama per hash config risiko (indeks penutup: MIN per grup tanpa baca tabel).
CREATE INDEX IF NOT EXISTS idx_risk_decisions_config ON risk_decisions (config_hash, decided_at);
