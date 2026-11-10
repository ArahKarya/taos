-- F5-1 (#88): memori built-in (FR-MEM-01). Entri disimpan sebagai array JSON satu-baris.
CREATE TABLE memory_notes (
    kind       TEXT PRIMARY KEY CHECK (kind IN ('agent_notes', 'operator_profile')),
    entries    TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
) STRICT;

-- Profil operator hanya berubah lewat usulan agent yang dikonfirmasi operator (B29).
CREATE TABLE memory_proposals (
    id         INTEGER PRIMARY KEY,
    kind       TEXT NOT NULL CHECK (kind = 'operator_profile'),
    entry      TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('pending', 'accepted', 'rejected')),
    created_at TEXT NOT NULL,
    decided_at TEXT
) STRICT;
