-- U1 (B58): indeks untuk daftar API control room (paginasi keyset, terbaru dulu, LIMIT kecil).
-- Tanpa indeks waktu ini setiap halaman memindai seluruh tabel lalu mengurutkan di B-tree
-- sementara; tabel-tabel ini tumbuh tanpa batas di Pi. Hanya indeks: tidak ada data yang berubah.
CREATE INDEX IF NOT EXISTS idx_signals_created ON signals (created_at);
CREATE INDEX IF NOT EXISTS idx_risk_decisions_decided ON risk_decisions (decided_at);
CREATE INDEX IF NOT EXISTS idx_fills_at ON fills (at);
CREATE INDEX IF NOT EXISTS idx_trades_opened ON trades (opened_at);
-- Keputusan terakhir per sinyal (subquery berkorelasi di daftar sinyal).
CREATE INDEX IF NOT EXISTS idx_intents_signal ON order_intents (signal_id);
-- Riwayat kill switch (endpoint /kill-switch).
CREATE INDEX IF NOT EXISTS idx_kill_switch_events_at ON kill_switch_events (at);
