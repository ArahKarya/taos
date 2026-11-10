-- F5-2 (#89): review latar belakang (FR-MEM-04): kapan terakhir, berapa trade, hasilnya.
CREATE TABLE memory_reviews (
    id     INTEGER PRIMARY KEY,
    at     TEXT NOT NULL,
    trades INTEGER NOT NULL CHECK (trades >= 0),
    status TEXT NOT NULL CHECK (status IN ('done', 'skipped', 'failed')),
    detail TEXT NOT NULL DEFAULT ''
) STRICT;
