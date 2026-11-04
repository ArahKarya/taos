-- F2: OMS (docs/specs/F2-trading-paper.md § F2-5).
-- Harga acuan order (harga fill terburuk saat disetujui) untuk committed exposure order in-flight
-- (PRD 8.1). Kolom tambahan memakai DEFAULT/NULL agar baris lama tetap valid.

ALTER TABLE orders ADD COLUMN price_ref ANY CHECK (price_ref IS NULL OR (typeof(price_ref) = 'text' AND price_ref GLOB '*[0-9]*' AND price_ref NOT GLOB '*[^0-9.-]*' AND price_ref NOT GLOB '?*-*' AND price_ref NOT GLOB '*.*.*'));

-- Satu baris posisi per (venue, simbol); id = '<venue>:<simbol>'.
CREATE UNIQUE INDEX ux_positions_venue_symbol ON positions (venue, symbol);
CREATE INDEX idx_orders_created ON orders (created_at);
CREATE INDEX idx_pnl_snapshots_at ON pnl_snapshots (at);
