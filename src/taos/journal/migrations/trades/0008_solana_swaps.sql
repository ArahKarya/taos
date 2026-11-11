-- F7-3 (#130): swap venue Solana live, satu baris per client_order_id (idempotensi).
-- signature + blockhash + last_valid_block_height dicatat SEBELUM transaksi dikirim, sehingga
-- restart bisa melanjutkan konfirmasi dan tidak pernah membangun swap kedua untuk order yang sama.
-- Jumlah token/harga = TEXT desimal; unit on-chain = TEXT bilangan bulat (u64 melewati INTEGER).
CREATE TABLE solana_swaps (
    venue                   TEXT NOT NULL,
    client_order_id         TEXT NOT NULL,
    symbol                  TEXT NOT NULL,
    side                    TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    qty                     TEXT NOT NULL,
    input_mint              TEXT NOT NULL,
    output_mint             TEXT NOT NULL,
    in_units                TEXT NOT NULL CHECK (in_units NOT GLOB '*[^0-9]*'),
    min_out_units           TEXT NOT NULL CHECK (min_out_units NOT GLOB '*[^0-9]*'),
    signature               TEXT UNIQUE,
    blockhash               TEXT,
    last_valid_block_height INTEGER,
    status                  TEXT NOT NULL
        CHECK (status IN ('pending', 'confirmed', 'failed', 'expired', 'rejected')),
    reason                  TEXT NOT NULL DEFAULT '',
    filled_qty              TEXT,
    price                   TEXT,
    fee                     TEXT,
    fee_asset               TEXT,
    slot                    INTEGER,
    created_at              TEXT NOT NULL,
    settled_at              TEXT,
    PRIMARY KEY (venue, client_order_id),
    CHECK (status = 'rejected' OR (signature IS NOT NULL AND blockhash IS NOT NULL
                                   AND last_valid_block_height IS NOT NULL))
) STRICT;

CREATE INDEX idx_solana_swaps_status ON solana_swaps (venue, status);
