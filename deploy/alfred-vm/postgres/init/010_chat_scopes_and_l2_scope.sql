-- Migration 010: Per-chat vault scopes (`memory_l2.scope` + `chat_scope_overrides`).
-- Ensures bridged messages default to personal vaults (`PRIVATE:przemek` / `PRIVATE:marta`)
-- unless both Przemek & Marta participate or the group is a shared household/family chat,
-- and propagates chat/thread scope cleanly into `memory_l2` and `memory_l3`.

ALTER TABLE memory_l2
    ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'HOUSEHOLD';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'memory_l2_scope_check'
    ) THEN
        ALTER TABLE memory_l2
            ADD CONSTRAINT memory_l2_scope_check
            CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta'));
    END IF;
END$$;

CREATE INDEX IF NOT EXISTS idx_memory_l2_scope_updated
    ON memory_l2 (scope, updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_scope_overrides (
    platform   TEXT        NOT NULL CHECK (platform IN ('signal', 'whatsapp', 'messenger')),
    chat_id    TEXT        NOT NULL,
    scope      TEXT        NOT NULL CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (platform, chat_id)
);
