-- Permanent STRICT_LOCAL raw transcript archive (L1).
-- Redis (redis-l1) serves only as a fast RAM cache; PostgreSQL retains L1 permanently
-- unless explicitly scrubbed by F16 ("zapomnij") or REMOTE_AUDIENCE (~60s scrub).

CREATE TABLE IF NOT EXISTS memory_l1 (
    utterance_id BIGSERIAL PRIMARY KEY,
    zone TEXT NOT NULL,
    speaker TEXT NOT NULL,
    text TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    session_id TEXT,
    search_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED
);
CREATE INDEX IF NOT EXISTS idx_memory_l1_zone_ts ON memory_l1 (zone, ts DESC);
CREATE INDEX IF NOT EXISTS idx_memory_l1_search_tsv ON memory_l1 USING GIN (search_tsv);
