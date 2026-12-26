-- Migration 008: Historical L2 full-text search index + chat archive -> L2/L3 compression tracking.
-- Safe to re-run (idempotent IF NOT EXISTS).

-- 1. Generated GIN FTS index on memory_l2 for fast hybrid FTS + pgvector historical thread lookup
ALTER TABLE memory_l2
    ADD COLUMN IF NOT EXISTS search_tsv tsvector
    GENERATED ALWAYS AS (
        to_tsvector(
            'simple',
            coalesce(active_topic, '') || ' ' || coalesce(rolling_summary, '')
        )
    ) STORED;

CREATE INDEX IF NOT EXISTS idx_memory_l2_search_tsv
    ON memory_l2 USING gin (search_tsv);

-- 2. Track which messages_archive rows have already been compressed into L2 (and onward into L3/KG)
ALTER TABLE messages_archive
    ADD COLUMN IF NOT EXISTS compressed_to_l2 BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE messages_archive
    ADD COLUMN IF NOT EXISTS l2_session_id TEXT;

CREATE INDEX IF NOT EXISTS idx_messages_archive_uncompressed
    ON messages_archive (platform, chat_id, sent_at)
    WHERE NOT compressed_to_l2;
