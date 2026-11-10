-- F5-3 (#90, review #97): strategi buatan agent hanya berjalan bila isi file persis sama dengan
-- yang ditinjau dan diaktifkan operator (`taos skill activate`).
CREATE TABLE skill_reviews (
    name        TEXT PRIMARY KEY,
    sha256      TEXT NOT NULL,
    reviewed_at TEXT NOT NULL
) STRICT;
