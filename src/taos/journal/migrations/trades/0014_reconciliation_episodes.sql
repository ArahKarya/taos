-- U2 review M5 (B59): awal episode mismatch rekonsiliasi dicari per venue dengan lompatan indeks
-- (baris buruk terakhir -> baris sehat terakhir sebelumnya -> baris buruk pertama sesudahnya),
-- bukan dengan memindai seluruh deretan mismatch. Hanya indeks: data tidak berubah.
CREATE INDEX IF NOT EXISTS idx_reconciliations_venue_status_at
    ON reconciliations (venue, status, at);
