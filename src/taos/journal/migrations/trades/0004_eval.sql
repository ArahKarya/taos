-- F2-10: evaluasi (docs/specs/F2-trading-paper.md § F2-10).
-- Siklus trade per posisi: dibuka saat qty 0 -> long, ditutup saat kembali flat (dust tidak
-- dihitung sebagai posisi). PnL = realized_pnl posisi saat tutup - saat buka, sudah setelah fee.
CREATE TABLE trades (
    id               TEXT PRIMARY KEY,
    venue            TEXT NOT NULL,
    symbol           TEXT NOT NULL,
    strategy_id      TEXT REFERENCES strategies (id),
    entry_order_id   TEXT NOT NULL REFERENCES orders (id),
    opened_at        TEXT NOT NULL,
    closed_at        TEXT,
    realized_at_open ANY NOT NULL CHECK ((typeof(realized_at_open) = 'text' AND realized_at_open GLOB '*[0-9]*' AND realized_at_open NOT GLOB '*[^0-9.-]*' AND realized_at_open NOT GLOB '?*-*' AND realized_at_open NOT GLOB '*.*.*')),
    realized_pnl     ANY CHECK (realized_pnl IS NULL OR (typeof(realized_pnl) = 'text' AND realized_pnl GLOB '*[0-9]*' AND realized_pnl NOT GLOB '*[^0-9.-]*' AND realized_pnl NOT GLOB '?*-*' AND realized_pnl NOT GLOB '*.*.*')),
    CHECK ((closed_at IS NULL) = (realized_pnl IS NULL))
) STRICT;

CREATE UNIQUE INDEX ux_trades_open ON trades (venue, symbol) WHERE closed_at IS NULL;
CREATE INDEX idx_trades_closed ON trades (closed_at);

-- R17 membedakan biaya yang dihargai dan yang tidak (keputusan spesifikasi nomor 2).
ALTER TABLE llm_costs ADD COLUMN priced INTEGER NOT NULL DEFAULT 1 CHECK (priced IN (0, 1));
CREATE INDEX idx_llm_costs_at ON llm_costs (at);

-- Puncak ekuitas untuk R16 dibaca di setiap evaluasi: indeks ekspresi agar tidak memindai tabel.
CREATE INDEX idx_pnl_snapshots_equity ON pnl_snapshots (CAST(equity AS REAL));
