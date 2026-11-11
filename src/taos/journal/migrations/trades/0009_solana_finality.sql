-- Review keamanan #130 (sisa): fill dicatat pada commitment `confirmed`; kolom ini mencatat hasil
-- cek ulang di `finalized`: 'unchecked' (belum), 'finalized' (aman), 'suspect' (tidak ada di
-- finalized setelah jarak slot aman, gagal, atau slot berbeda: operator diberi tahu, posisi
-- journal TIDAK diubah otomatis). Fee transaksi FAILED memakai kolom fee/fee_asset yang sudah ada
-- (filled_qty tetap NULL), sehingga tidak butuh kolom baru.
ALTER TABLE solana_swaps ADD COLUMN finality TEXT NOT NULL DEFAULT 'unchecked'
    CHECK (finality IN ('unchecked', 'finalized', 'suspect'));
