-- B56: fee jaringan transaksi on-chain yang MENDARAT tetapi GAGAL (mis. slippage terlampaui)
-- tetap terbayar. OMS membukukannya ke PnL terealisasi posisi simbolnya, sekali per transaksi.
-- Satu baris per (venue, tx_id = signature); PRIMARY KEY + `booked_at IS NULL` pada UPDATE = idempoten
-- lintas retry, restart, dan `taos dex resolve`.
--   native_units  fee dari meta transaksi (lamport, bilangan bulat); NULL = belum terbaca.
--   amount        fee dalam token quote simbol; NULL = belum bisa dinilai (tanpa harga native).
--   booked_at     NULL = TERTUNDA: ekuitas dianggap tidak lengkap, order pembuka ditolak (R15/R16)
--                 sampai venue melaporkannya lagi dengan nilai. Tidak pernah dianggap nol.
CREATE TABLE tx_fees (
    venue        TEXT NOT NULL,
    tx_id        TEXT NOT NULL,
    order_id     TEXT REFERENCES orders (id),
    symbol       TEXT NOT NULL,
    native_units TEXT CHECK (native_units IS NULL OR (native_units != ''
                                                      AND native_units NOT GLOB '*[^0-9]*')),
    native_asset TEXT NOT NULL,
    amount       ANY CHECK (amount IS NULL OR (typeof(amount) = 'text' AND amount GLOB '*[0-9]*' AND amount NOT GLOB '*[^0-9.]*' AND amount NOT GLOB '*.*.*')),
    at           TEXT NOT NULL,
    recorded_at  TEXT NOT NULL,
    booked_at    TEXT,
    PRIMARY KEY (venue, tx_id),
    CHECK (booked_at IS NULL OR (amount IS NOT NULL AND native_units IS NOT NULL))
) STRICT;

CREATE INDEX idx_tx_fees_pending ON tx_fees (venue, booked_at);

-- Venue Solana: lamport fee transaksi FAILED dari meta (NULL = belum terbaca, dicoba lagi tiap
-- sinkron). Baris FAILED sebelum migrasi ini tidak pernah dilaporkan ke OMS (fee_tracked = 0):
-- lamport-nya tidak tersimpan, jadi tidak bisa dibukukan tanpa menebak; `taos status` tetap
-- menampilkannya sebagai fee yang tidak dibukukan.
ALTER TABLE solana_swaps ADD COLUMN fee_lamports INTEGER
    CHECK (fee_lamports IS NULL OR fee_lamports >= 0);
ALTER TABLE solana_swaps ADD COLUMN fee_tracked INTEGER NOT NULL DEFAULT 1
    CHECK (fee_tracked IN (0, 1));
UPDATE solana_swaps SET fee_tracked = 0 WHERE status = 'failed';
