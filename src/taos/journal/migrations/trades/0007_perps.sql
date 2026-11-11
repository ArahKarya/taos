-- F6 (#103/#104): event perps dari venue yang tidak berasal dari order TAOS. Funding dibayar
-- atau diterima per jam; likuidasi menutup posisi di harga likuidasi (margin isolated hangus).
-- positions.leverage dan liquidation_price sudah ada sejak 0001.
CREATE TABLE perp_events (
    id      TEXT PRIMARY KEY,
    venue   TEXT NOT NULL,
    symbol  TEXT NOT NULL,
    kind    TEXT NOT NULL CHECK (kind IN ('funding', 'liquidation')),
    qty     ANY NOT NULL CHECK ((typeof(qty) = 'text' AND qty GLOB '*[0-9]*' AND qty NOT GLOB '*[^0-9.-]*' AND qty NOT GLOB '?*-*' AND qty NOT GLOB '*.*.*')),
    price   ANY NOT NULL CHECK ((typeof(price) = 'text' AND price GLOB '*[0-9]*' AND price NOT GLOB '*[^0-9.-]*' AND price NOT GLOB '?*-*' AND price NOT GLOB '*.*.*')),
    amount  ANY NOT NULL CHECK ((typeof(amount) = 'text' AND amount GLOB '*[0-9]*' AND amount NOT GLOB '*[^0-9.-]*' AND amount NOT GLOB '?*-*' AND amount NOT GLOB '*.*.*')),
    period  TEXT NOT NULL,
    at      TEXT NOT NULL,
    UNIQUE (venue, symbol, kind, period)
) STRICT;

-- Log event sisi bursa paper (terpisah dari journal OMS, seperti paper_orders vs orders).
CREATE TABLE paper_perp_events (
    id      TEXT PRIMARY KEY,
    venue   TEXT NOT NULL,
    symbol  TEXT NOT NULL,
    kind    TEXT NOT NULL CHECK (kind IN ('funding', 'liquidation')),
    qty     ANY NOT NULL CHECK ((typeof(qty) = 'text' AND qty GLOB '*[0-9]*' AND qty NOT GLOB '*[^0-9.-]*' AND qty NOT GLOB '?*-*' AND qty NOT GLOB '*.*.*')),
    price   ANY NOT NULL CHECK ((typeof(price) = 'text' AND price GLOB '*[0-9]*' AND price NOT GLOB '*[^0-9.-]*' AND price NOT GLOB '?*-*' AND price NOT GLOB '*.*.*')),
    amount  ANY NOT NULL CHECK ((typeof(amount) = 'text' AND amount GLOB '*[0-9]*' AND amount NOT GLOB '*[^0-9.-]*' AND amount NOT GLOB '?*-*' AND amount NOT GLOB '*.*.*')),
    period  TEXT NOT NULL,
    at      TEXT NOT NULL,
    UNIQUE (venue, symbol, kind, period)
) STRICT;

-- State akun paper perps (margin isolated per posisi).
CREATE TABLE paper_perp_positions (
    venue     TEXT NOT NULL,
    symbol    TEXT NOT NULL,
    qty       ANY NOT NULL CHECK ((typeof(qty) = 'text' AND qty GLOB '*[0-9]*' AND qty NOT GLOB '*[^0-9.-]*' AND qty NOT GLOB '?*-*' AND qty NOT GLOB '*.*.*')),
    avg_entry ANY NOT NULL CHECK ((typeof(avg_entry) = 'text' AND avg_entry GLOB '*[0-9]*' AND avg_entry NOT GLOB '*[^0-9.-]*' AND avg_entry NOT GLOB '?*-*' AND avg_entry NOT GLOB '*.*.*')),
    margin    ANY NOT NULL CHECK ((typeof(margin) = 'text' AND margin GLOB '*[0-9]*' AND margin NOT GLOB '*[^0-9.-]*' AND margin NOT GLOB '?*-*' AND margin NOT GLOB '*.*.*')),
    leverage  ANY NOT NULL CHECK ((typeof(leverage) = 'text' AND leverage GLOB '*[0-9]*' AND leverage NOT GLOB '*[^0-9.-]*' AND leverage NOT GLOB '?*-*' AND leverage NOT GLOB '*.*.*')),
    PRIMARY KEY (venue, symbol)
) STRICT;

-- Leverage order paper perps (limit/stop yang terisi belakangan butuh leverage pembukanya).
ALTER TABLE paper_orders ADD COLUMN leverage TEXT;
