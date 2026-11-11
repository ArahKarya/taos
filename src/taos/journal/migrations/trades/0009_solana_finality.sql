-- Review keamanan #130 (sisa): fill dicatat pada commitment `confirmed`; kolom ini mencatat hasil
-- cek ulang di `finalized` (venues/solana_finality.py):
--   unchecked  belum diputuskan (dicek ulang, paling banyak 5 baris per sinkron);
--   finalized  terlihat di finalized tanpa error di slot yang sama;
--   suspect    hilang dua kali pengamatan, gagal, atau slot lain: operator diberi tahu, posisi
--              journal TIDAK diubah; masih dicek ulang beberapa kali dan bisa pulih ke finalized;
--   unverified tidak bisa dinilai (slot tidak diketahui / fill lama, RPC bisa memangkas riwayat);
--   legacy     sudah confirmed sebelum migrasi ini: tidak dicek (riwayat lama bisa tidak ada).
-- finality_misses = jumlah pengamatan "tidak ditemukan"; finality_alerted = peringatan suspect
-- sudah terkirim (penanda di tabel: gagal kirim diulang, restart tidak kehilangan peringatan).
-- Fee transaksi FAILED memakai kolom fee/fee_asset yang sudah ada (filled_qty tetap NULL).
ALTER TABLE solana_swaps ADD COLUMN finality TEXT NOT NULL DEFAULT 'unchecked'
    CHECK (finality IN ('unchecked', 'finalized', 'suspect', 'unverified', 'legacy'));
ALTER TABLE solana_swaps ADD COLUMN finality_misses INTEGER NOT NULL DEFAULT 0;
ALTER TABLE solana_swaps ADD COLUMN finality_alerted INTEGER NOT NULL DEFAULT 0
    CHECK (finality_alerted IN (0, 1));
UPDATE solana_swaps SET finality = 'legacy' WHERE status = 'confirmed';
