-- F3-2 (keputusan B22): saldo akun live yang sudah ada sebelum TAOS, milik operator.
-- Tidak pernah dijual atau dihitung sebagai posisi; rekonsiliasi membandingkan sisanya.
CREATE TABLE external_balances (
    venue       TEXT NOT NULL,
    asset       TEXT NOT NULL,
    qty         ANY NOT NULL CHECK ((typeof(qty) = 'text' AND qty GLOB '*[0-9]*' AND qty NOT GLOB '*[^0-9.-]*' AND qty NOT GLOB '?*-*' AND qty NOT GLOB '*.*.*')),
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (venue, asset)
) STRICT;

-- Penanda baseline sudah dicatat (juga saat akun kosong selain modal TAOS).
CREATE TABLE external_baselines (
    venue       TEXT PRIMARY KEY,
    recorded_at TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT ''
) STRICT;
