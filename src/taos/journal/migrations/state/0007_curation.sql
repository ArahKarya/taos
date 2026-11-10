-- F5-4 (#91): riwayat evaluasi kurator per strategi (FR-SKL-04, B28).
CREATE TABLE strategy_curation (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    evaluated_at  TEXT NOT NULL,
    verdict       TEXT NOT NULL CHECK (verdict IN ('good', 'bad', 'insufficient')),
    status_before TEXT NOT NULL,
    status_after  TEXT NOT NULL,
    detail        TEXT NOT NULL DEFAULT ''
) STRICT;
CREATE INDEX idx_strategy_curation_name ON strategy_curation (name, id);
