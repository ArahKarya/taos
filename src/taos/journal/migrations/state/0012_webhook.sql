-- B54 (review M2): sub-budget harian webhook masuk, terpisah dari budget LLM, bertahan restart.
CREATE TABLE webhook_usage (
    day  TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('wake', 'pipeline')),
    used INTEGER NOT NULL CHECK (used >= 0),
    PRIMARY KEY (day, kind)
) STRICT;
