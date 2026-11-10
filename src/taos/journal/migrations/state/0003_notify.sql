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

-- Antrian keluar persisten, satu baris per penerima: dihapus hanya setelah Telegram menerima,
-- jadi restart atau Telegram yang tak terjangkau tidak menghilangkan notifikasi.
CREATE TABLE notify_outbox (
    id         INTEGER PRIMARY KEY,
    chat_id    INTEGER NOT NULL,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;
CREATE INDEX idx_notify_outbox_chat ON notify_outbox (chat_id, id);

-- Jumlah notifikasi yang dibuang karena antrian penuh, disebut di pesan berikutnya.
CREATE TABLE notify_dropped (
    chat_id INTEGER PRIMARY KEY,
    count   INTEGER NOT NULL CHECK (count >= 0)
) STRICT;
