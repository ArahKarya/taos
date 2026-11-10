-- F4-4 (#70): notifier membaca journal dengan kursor rowid per tabel, supaya restart tidak
-- mengirim ulang atau melewatkan notifikasi.
CREATE TABLE notify_cursors (
    source     TEXT PRIMARY KEY,
    last_rowid INTEGER NOT NULL CHECK (last_rowid >= 0)
) STRICT;

-- Satu baris per kejadian sekali-per-hari (ringkasan harian, budget LLM habis).
CREATE TABLE notify_daily (
    kind    TEXT NOT NULL,
    day     TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    PRIMARY KEY (kind, day)
) STRICT;
