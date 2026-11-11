-- F6-1 (#103): perps. positions.leverage dan liquidation_price sudah ada sejak 0001.
-- Funding dibayar/diterima per jam (B33); masuk PnL terealisasi posisi.
CREATE TABLE funding_payments (
    id        TEXT PRIMARY KEY,
    venue     TEXT NOT NULL,
    symbol    TEXT NOT NULL,
    qty       ANY NOT NULL CHECK ((typeof(qty) = 'text' AND qty GLOB '*[0-9]*' AND qty NOT GLOB '*[^0-9.-]*' AND qty NOT GLOB '?*-*' AND qty NOT GLOB '*.*.*')),
    mark      ANY NOT NULL CHECK ((typeof(mark) = 'text' AND mark GLOB '*[0-9]*' AND mark NOT GLOB '*[^0-9.-]*' AND mark NOT GLOB '?*-*' AND mark NOT GLOB '*.*.*')),
    rate      ANY NOT NULL CHECK ((typeof(rate) = 'text' AND rate GLOB '*[0-9]*' AND rate NOT GLOB '*[^0-9.-]*' AND rate NOT GLOB '?*-*' AND rate NOT GLOB '*.*.*')),
    amount    ANY NOT NULL CHECK ((typeof(amount) = 'text' AND amount GLOB '*[0-9]*' AND amount NOT GLOB '*[^0-9.-]*' AND amount NOT GLOB '?*-*' AND amount NOT GLOB '*.*.*')),
    period    TEXT NOT NULL,
    at        TEXT NOT NULL,
    UNIQUE (venue, symbol, period)
) STRICT;
