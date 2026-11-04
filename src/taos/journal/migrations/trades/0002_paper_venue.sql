-- F2: state paper venue (docs/specs/F2-trading-paper.md § F2-3). Uang = teks desimal
-- (lihat 0001). Paper venue adalah "bursa" tiruan; tabel ini miliknya, bukan milik OMS.

CREATE TABLE paper_balances (
    venue  TEXT NOT NULL,
    asset  TEXT NOT NULL,
    free   ANY NOT NULL CHECK ((typeof(free) = 'text' AND free GLOB '*[0-9]*' AND free NOT GLOB '*[^0-9.-]*' AND free NOT GLOB '?*-*' AND free NOT GLOB '*.*.*')),
    locked ANY NOT NULL CHECK ((typeof(locked) = 'text' AND locked GLOB '*[0-9]*' AND locked NOT GLOB '*[^0-9.-]*' AND locked NOT GLOB '?*-*' AND locked NOT GLOB '*.*.*')),
    PRIMARY KEY (venue, asset),
    CHECK (CAST(free AS REAL) >= 0 AND CAST(locked AS REAL) >= 0)
) STRICT;

CREATE TABLE paper_orders (
    venue           TEXT NOT NULL,
    client_order_id TEXT NOT NULL,
    venue_order_id  TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    side            TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    type            TEXT NOT NULL CHECK (
        type IN ('market', 'limit', 'stop_market', 'stop_limit', 'take_profit_market')
    ),
    qty             ANY NOT NULL CHECK ((typeof(qty) = 'text' AND qty GLOB '*[0-9]*' AND qty NOT GLOB '*[^0-9.-]*' AND qty NOT GLOB '?*-*' AND qty NOT GLOB '*.*.*')),
    filled_qty      ANY NOT NULL CHECK ((typeof(filled_qty) = 'text' AND filled_qty GLOB '*[0-9]*' AND filled_qty NOT GLOB '*[^0-9.-]*' AND filled_qty NOT GLOB '?*-*' AND filled_qty NOT GLOB '*.*.*')),
    limit_price     ANY CHECK (limit_price IS NULL OR (typeof(limit_price) = 'text' AND limit_price GLOB '*[0-9]*' AND limit_price NOT GLOB '*[^0-9.-]*' AND limit_price NOT GLOB '?*-*' AND limit_price NOT GLOB '*.*.*')),
    trigger_price   ANY CHECK (trigger_price IS NULL OR (typeof(trigger_price) = 'text' AND trigger_price GLOB '*[0-9]*' AND trigger_price NOT GLOB '*[^0-9.-]*' AND trigger_price NOT GLOB '?*-*' AND trigger_price NOT GLOB '*.*.*')),
    reduce_only     INTEGER NOT NULL CHECK (reduce_only IN (0, 1)),
    triggered       INTEGER NOT NULL DEFAULT 0 CHECK (triggered IN (0, 1)),
    locked_asset    TEXT NOT NULL,
    locked_amount   ANY NOT NULL CHECK ((typeof(locked_amount) = 'text' AND locked_amount GLOB '*[0-9]*' AND locked_amount NOT GLOB '*[^0-9.-]*' AND locked_amount NOT GLOB '?*-*' AND locked_amount NOT GLOB '*.*.*')),
    status          TEXT NOT NULL CHECK (status IN (
        'SUBMITTED', 'PARTIALLY_FILLED', 'FILLED', 'CANCELLED', 'EXPIRED', 'VENUE_REJECTED'
    )),
    reason          TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (venue, client_order_id)
) STRICT;

CREATE INDEX idx_paper_orders_open ON paper_orders (venue, status);

CREATE TABLE paper_fills (
    venue           TEXT NOT NULL,
    venue_fill_id   TEXT NOT NULL,
    client_order_id TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    side            TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    qty             ANY NOT NULL CHECK ((typeof(qty) = 'text' AND qty GLOB '*[0-9]*' AND qty NOT GLOB '*[^0-9.-]*' AND qty NOT GLOB '?*-*' AND qty NOT GLOB '*.*.*')),
    price           ANY NOT NULL CHECK ((typeof(price) = 'text' AND price GLOB '*[0-9]*' AND price NOT GLOB '*[^0-9.-]*' AND price NOT GLOB '?*-*' AND price NOT GLOB '*.*.*')),
    fee             ANY NOT NULL CHECK ((typeof(fee) = 'text' AND fee GLOB '*[0-9]*' AND fee NOT GLOB '*[^0-9.-]*' AND fee NOT GLOB '?*-*' AND fee NOT GLOB '*.*.*')),
    fee_asset       TEXT NOT NULL,
    at              TEXT NOT NULL,
    seq             INTEGER NOT NULL,
    PRIMARY KEY (venue, venue_fill_id),
    FOREIGN KEY (venue, client_order_id) REFERENCES paper_orders (venue, client_order_id)
) STRICT;

CREATE INDEX idx_paper_fills_at ON paper_fills (venue, at);
