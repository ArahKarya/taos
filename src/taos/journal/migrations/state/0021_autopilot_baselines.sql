-- A1 review M1: jangkar tune autopilot. Bila strategi belum punya versi operator di
-- `strategy_versions`, teks berkas saat autopilot PERTAMA kali men-tune-nya disimpan di sini;
-- setiap nilai yang disetel autopilot harus tetap di [0.5x, 1.5x] nilai baseline ini.
-- Ditulis HANYA oleh daemon (satu kali per strategi, INSERT OR IGNORE).
CREATE TABLE autopilot_baselines (
    strategy    TEXT PRIMARY KEY,
    sha256      TEXT NOT NULL,
    content     TEXT NOT NULL,
    created_at  TEXT NOT NULL
) STRICT;
CREATE TRIGGER autopilot_baselines_no_update BEFORE UPDATE ON autopilot_baselines BEGIN
    SELECT RAISE(ABORT, 'autopilot_baselines is write-once');
END;
