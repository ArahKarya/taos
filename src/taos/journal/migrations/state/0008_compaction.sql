-- F5-6 (#93): kompresi konteks (FR-CORE-08). Pesan lama tidak dihapus (audit), hanya ditandai
-- `compacted`; ringkasan (`is_summary`) dimuat paling depan.
ALTER TABLE messages ADD COLUMN compacted INTEGER NOT NULL DEFAULT 0 CHECK (compacted IN (0, 1));
ALTER TABLE messages ADD COLUMN is_summary INTEGER NOT NULL DEFAULT 0 CHECK (is_summary IN (0, 1));
