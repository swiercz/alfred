-- Migration 011: Unified visibility scopes & privacy flags across L1, L2, L3, and chat archives.
-- Enables cascading reclassification of facts (L3 -> source L2 -> source L1 & archived messages)
-- across Public, Relatives, Caretaker, Family (HOUSEHOLD), Adults-only, and Personal Vaults (PRIVATE:* / SECRET).

ALTER TABLE memory_l1
    ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
    ADD COLUMN IF NOT EXISTS flags TEXT[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS hidden_from TEXT[] NOT NULL DEFAULT '{}';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'memory_l1_scope_check'
    ) THEN
        ALTER TABLE memory_l1
            ADD CONSTRAINT memory_l1_scope_check
            CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta'));
    END IF;
END$$;

CREATE INDEX IF NOT EXISTS idx_memory_l1_scope_ts
    ON memory_l1 (scope, ts DESC);

ALTER TABLE memory_l2
    ADD COLUMN IF NOT EXISTS flags TEXT[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS hidden_from TEXT[] NOT NULL DEFAULT '{}';

ALTER TABLE messages_archive
    ADD COLUMN IF NOT EXISTS flags TEXT[] NOT NULL DEFAULT '{}';

ALTER TABLE message_digests
    ADD COLUMN IF NOT EXISTS flags TEXT[] NOT NULL DEFAULT '{}';
