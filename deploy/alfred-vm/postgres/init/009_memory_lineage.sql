-- Migration 009: Full L1 -> L2 <-> L3 memory lineage & incremental dreaming watermarks.
-- Enables:
--   1. Tracking which L1 utterances belong to which L2 thread (`memory_l1.session_id` indexes).
--   2. Watermarks on `memory_l2` (`consolidated_at`, `deep_consolidated_at`, `needs_recompress`)
--      so hourly/nightly/weekly dreaming never re-processes unchanged threads and automatically
--      re-summarizes threads whose L1 text was refined by 2nd-pass Whisper.
--   3. M:N provenance table `memory_l3_sources` linking each L3 fact to every L2 thread that
--      extracted, corroborated, or updated it (cascading cleanly on deletes; vaults stay isolated).

CREATE INDEX IF NOT EXISTS idx_memory_l1_session_id
    ON memory_l1 (session_id)
    WHERE session_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_memory_l1_unlinked
    ON memory_l1 (zone, ts ASC)
    WHERE session_id IS NULL;

ALTER TABLE memory_l2
    ADD COLUMN IF NOT EXISTS consolidated_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS deep_consolidated_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS needs_recompress BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX IF NOT EXISTS idx_memory_l2_pending_l3
    ON memory_l2 (updated_at ASC)
    WHERE consolidated_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_memory_l2_needs_recompress
    ON memory_l2 (updated_at ASC)
    WHERE needs_recompress = TRUE;

CREATE TABLE IF NOT EXISTS memory_l3_sources (
    fact_id       BIGINT      NOT NULL REFERENCES memory_l3(fact_id) ON DELETE CASCADE,
    l2_session_id TEXT        NOT NULL REFERENCES memory_l2(session_id) ON DELETE CASCADE,
    relation_type TEXT        NOT NULL DEFAULT 'extracted'
                  CHECK (relation_type IN ('extracted', 'corroborated', 'updated')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (fact_id, l2_session_id, relation_type)
);

CREATE INDEX IF NOT EXISTS idx_memory_l3_sources_l2
    ON memory_l3_sources (l2_session_id);

CREATE INDEX IF NOT EXISTS idx_memory_l3_sources_fact
    ON memory_l3_sources (fact_id);
