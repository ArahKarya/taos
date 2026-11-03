-- Skema awal trades.db (PRD bagian 10). Waktu: TEXT ISO-8601 UTC.
--
-- Harga, qty, dan nilai uang selalu disimpan sebagai teks desimal (taos.journal.decimal_codec).
-- Kolom TEXT biasa (bahkan di tabel STRICT) diam-diam mengubah float 0.001 menjadi '0.001',
-- sehingga float yang lolos tanpa codec tidak akan pernah ketahuan. Karena itu kolom uang
-- bertipe ANY (tidak dikonversi di tabel STRICT) dengan CHECK typeof = 'text'.

CREATE TABLE strategies (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    version    TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('draft', 'active', 'watch', 'archived')),
    pinned     INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1)),
    created_by TEXT NOT NULL CHECK (created_by IN ('operator', 'agent')),
    created_at TEXT NOT NULL,
    UNIQUE (name, version)
) STRICT;

CREATE TABLE signals (
    id              TEXT PRIMARY KEY,
    strategy_id     TEXT NOT NULL REFERENCES strategies (id),
    symbol          TEXT NOT NULL,
    venue           TEXT NOT NULL,
    direction       TEXT NOT NULL CHECK (direction IN ('long', 'short', 'flat')),
    strength        ANY CHECK (strength IS NULL OR typeof(strength) = 'text'),
    rationale       TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL CHECK (source IN ('scan', 'monitor', 'webhook', 'operator')),
    session_id      TEXT NOT NULL,
    message_id      TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at      TEXT NOT NULL
) STRICT;

CREATE TABLE order_intents (
    id                 TEXT PRIMARY KEY,
    signal_id          TEXT REFERENCES signals (id),
    -- NULL untuk order operator/guardian yang tidak berasal dari strategi.
    strategy_id        TEXT REFERENCES strategies (id),
    venue              TEXT NOT NULL,
    symbol             TEXT NOT NULL,
    side               TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    type               TEXT NOT NULL CHECK (
        type IN ('market', 'limit', 'stop_market', 'stop_limit', 'take_profit_market')
    ),
    qty                ANY NOT NULL CHECK (typeof(qty) = 'text'),
    limit_price        ANY CHECK (limit_price IS NULL OR typeof(limit_price) = 'text'),
    trigger_price      ANY CHECK (trigger_price IS NULL OR typeof(trigger_price) = 'text'),
    attached_stop_loss ANY CHECK (
        attached_stop_loss IS NULL OR typeof(attached_stop_loss) = 'text'
    ),
    reduce_only        INTEGER NOT NULL DEFAULT 0 CHECK (reduce_only IN (0, 1)),
    leverage           ANY CHECK (leverage IS NULL OR typeof(leverage) = 'text'),
    origin             TEXT NOT NULL CHECK (origin IN ('agent', 'operator', 'guardian')),
    rationale          TEXT NOT NULL DEFAULT '',
    session_id         TEXT NOT NULL,
    message_id         TEXT NOT NULL,
    created_at         TEXT NOT NULL
) STRICT;

CREATE TABLE risk_decisions (
    id               TEXT PRIMARY KEY,
    intent_id        TEXT NOT NULL REFERENCES order_intents (id),
    decision         TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
    failed_check     TEXT,
    failure_category TEXT CHECK (
        failure_category IS NULL OR failure_category IN ('policy', 'transient')
    ),
    details_json     TEXT NOT NULL,
    config_hash      TEXT NOT NULL,
    decided_at       TEXT NOT NULL,
    -- Penolakan wajib menyebut pemeriksaan yang gagal; persetujuan tidak boleh punya kategori gagal.
    CHECK ((decision = 'approved' AND failed_check IS NULL AND failure_category IS NULL)
           OR (decision = 'rejected' AND failed_check IS NOT NULL))
) STRICT;

CREATE TABLE orders (
    id              TEXT PRIMARY KEY,
    intent_id       TEXT NOT NULL REFERENCES order_intents (id),
    parent_order_id TEXT REFERENCES orders (id),
    role            TEXT NOT NULL CHECK (role IN ('entry', 'protective_stop', 'take_profit', 'close')),
    client_order_id TEXT NOT NULL UNIQUE,
    venue_order_id  TEXT,
    status          TEXT NOT NULL CHECK (status IN (
        'PROPOSED', 'APPROVED', 'REJECTED', 'SUBMITTING', 'SUBMITTED', 'PARTIALLY_FILLED',
        'FILLED', 'CANCELLED', 'EXPIRED', 'VENUE_REJECTED'
    )),
    qty             ANY NOT NULL CHECK (typeof(qty) = 'text'),
    filled_qty      ANY NOT NULL CHECK (typeof(filled_qty) = 'text'),
    net_qty         ANY NOT NULL CHECK (typeof(net_qty) = 'text'),
    avg_price       ANY CHECK (avg_price IS NULL OR typeof(avg_price) = 'text'),
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
) STRICT;

CREATE TABLE order_events (
    id           TEXT PRIMARY KEY,
    order_id     TEXT NOT NULL REFERENCES orders (id),
    from_status  TEXT,
    to_status    TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    at           TEXT NOT NULL
) STRICT;

CREATE TABLE fills (
    id            TEXT PRIMARY KEY,
    order_id      TEXT NOT NULL REFERENCES orders (id),
    venue         TEXT NOT NULL,
    venue_fill_id TEXT NOT NULL,
    qty           ANY NOT NULL CHECK (typeof(qty) = 'text'),
    price         ANY NOT NULL CHECK (typeof(price) = 'text'),
    fee           ANY NOT NULL CHECK (typeof(fee) = 'text'),
    fee_asset     TEXT NOT NULL,
    at            TEXT NOT NULL,
    UNIQUE (venue, venue_fill_id)
) STRICT;

CREATE TABLE positions (
    id                TEXT PRIMARY KEY,
    venue             TEXT NOT NULL,
    symbol            TEXT NOT NULL,
    strategy_id       TEXT REFERENCES strategies (id),
    qty               ANY NOT NULL CHECK (typeof(qty) = 'text'),
    dust_qty          ANY NOT NULL CHECK (typeof(dust_qty) = 'text'),
    avg_entry         ANY CHECK (avg_entry IS NULL OR typeof(avg_entry) = 'text'),
    stop_price        ANY CHECK (stop_price IS NULL OR typeof(stop_price) = 'text'),
    stop_mode         TEXT CHECK (stop_mode IS NULL OR stop_mode IN ('native', 'guardian')),
    stop_order_id     TEXT REFERENCES orders (id),
    realized_pnl      ANY NOT NULL CHECK (typeof(realized_pnl) = 'text'),
    unrealized_pnl    ANY NOT NULL CHECK (typeof(unrealized_pnl) = 'text'),
    leverage          ANY CHECK (leverage IS NULL OR typeof(leverage) = 'text'),
    liquidation_price ANY CHECK (liquidation_price IS NULL OR typeof(liquidation_price) = 'text'),
    updated_at        TEXT NOT NULL
) STRICT;

CREATE TABLE pnl_snapshots (
    id         TEXT PRIMARY KEY,
    profile    TEXT NOT NULL,
    equity     ANY NOT NULL CHECK (typeof(equity) = 'text'),
    realized   ANY NOT NULL CHECK (typeof(realized) = 'text'),
    unrealized ANY NOT NULL CHECK (typeof(unrealized) = 'text'),
    llm_cost   ANY NOT NULL CHECK (typeof(llm_cost) = 'text'),
    at         TEXT NOT NULL
) STRICT;

CREATE TABLE kill_switch_events (
    id      TEXT PRIMARY KEY,
    scope   TEXT NOT NULL CHECK (scope IN ('global', 'venue')),
    venue   TEXT,
    mode    TEXT NOT NULL CHECK (mode IN ('kill', 'panic')),
    action  TEXT NOT NULL CHECK (action IN ('on', 'off')),
    -- Daftar pemicu terbuka (operator/R15/R16/breaker/stop_failure/...), jadi tanpa CHECK.
    trigger TEXT NOT NULL,
    actor   TEXT NOT NULL,
    at      TEXT NOT NULL,
    CHECK ((scope = 'global' AND venue IS NULL) OR (scope = 'venue' AND venue IS NOT NULL))
) STRICT;

CREATE TABLE guardian_events (
    id          TEXT PRIMARY KEY,
    position_id TEXT NOT NULL REFERENCES positions (id),
    event       TEXT NOT NULL CHECK (event IN ('registered', 'triggered', 'executed', 'failed')),
    price       ANY CHECK (price IS NULL OR typeof(price) = 'text'),
    at          TEXT NOT NULL
) STRICT;

CREATE TABLE reconciliations (
    id                TEXT PRIMARY KEY,
    venue             TEXT NOT NULL,
    -- ok: cocok; dust_only: selisih hanya dust (FR-OMS-03); mismatch: venue diblokir; error: gagal.
    status            TEXT NOT NULL CHECK (status IN ('ok', 'dust_only', 'mismatch', 'error')),
    diffs_json        TEXT NOT NULL DEFAULT '[]',
    dust_ignored_json TEXT NOT NULL DEFAULT '[]',
    at                TEXT NOT NULL
) STRICT;

CREATE TABLE llm_costs (
    id            TEXT PRIMARY KEY,
    session_id    TEXT NOT NULL,
    strategy_id   TEXT REFERENCES strategies (id),
    signal_id     TEXT REFERENCES signals (id),
    model         TEXT NOT NULL,
    task          TEXT NOT NULL,
    input_tokens  INTEGER NOT NULL CHECK (input_tokens >= 0),
    output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0),
    cost_usd      ANY NOT NULL CHECK (typeof(cost_usd) = 'text'),
    at            TEXT NOT NULL
) STRICT;

CREATE INDEX idx_signals_strategy ON signals (strategy_id, created_at);
CREATE INDEX idx_intents_session ON order_intents (session_id);
CREATE INDEX idx_risk_decisions_intent ON risk_decisions (intent_id);
CREATE INDEX idx_orders_intent ON orders (intent_id);
CREATE INDEX idx_orders_status ON orders (status);
CREATE INDEX idx_order_events_order ON order_events (order_id, at);
CREATE INDEX idx_fills_order ON fills (order_id);
CREATE INDEX idx_positions_venue_symbol ON positions (venue, symbol);
CREATE INDEX idx_llm_costs_session ON llm_costs (session_id);

-- FTS5 atas rationale sinyal dan intent; source/source_id menunjuk baris asal.
CREATE VIRTUAL TABLE trades_fts USING fts5 (
    rationale,
    source UNINDEXED,
    source_id UNINDEXED
);

CREATE TRIGGER signals_fts_insert AFTER INSERT ON signals BEGIN
    INSERT INTO trades_fts (rationale, source, source_id) VALUES (new.rationale, 'signals', new.id);
END;
CREATE TRIGGER signals_fts_update AFTER UPDATE OF rationale ON signals BEGIN
    DELETE FROM trades_fts WHERE source = 'signals' AND source_id = old.id;
    INSERT INTO trades_fts (rationale, source, source_id) VALUES (new.rationale, 'signals', new.id);
END;
CREATE TRIGGER signals_fts_delete AFTER DELETE ON signals BEGIN
    DELETE FROM trades_fts WHERE source = 'signals' AND source_id = old.id;
END;

CREATE TRIGGER intents_fts_insert AFTER INSERT ON order_intents BEGIN
    INSERT INTO trades_fts (rationale, source, source_id)
    VALUES (new.rationale, 'order_intents', new.id);
END;
CREATE TRIGGER intents_fts_update AFTER UPDATE OF rationale ON order_intents BEGIN
    DELETE FROM trades_fts WHERE source = 'order_intents' AND source_id = old.id;
    INSERT INTO trades_fts (rationale, source, source_id)
    VALUES (new.rationale, 'order_intents', new.id);
END;
CREATE TRIGGER intents_fts_delete AFTER DELETE ON order_intents BEGIN
    DELETE FROM trades_fts WHERE source = 'order_intents' AND source_id = old.id;
END;
