-- 007_messages_archive.sql: Unified STRICT_LOCAL archive for Signal, WhatsApp RO, and Messenger RO
-- Matches DESIGN.md sec. 3.3.B (messages_archive, message_digests) + F17/U22 bridge health monitor.

CREATE TABLE IF NOT EXISTS messages_archive (
    msg_id BIGSERIAL PRIMARY KEY,
    platform TEXT NOT NULL CHECK (platform IN ('signal', 'whatsapp', 'messenger')),
    external_event_id TEXT NOT NULL UNIQUE,
    chat_id TEXT NOT NULL,
    chat_name TEXT NOT NULL DEFAULT '',
    is_group BOOLEAN NOT NULL DEFAULT FALSE,
    sender_name TEXT NOT NULL DEFAULT '',
    owner_user_id TEXT NOT NULL DEFAULT 'przemek',
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
    kind TEXT NOT NULL DEFAULT 'text' CHECK (kind IN ('text', 'voice', 'image')),
    content TEXT NOT NULL,
    asr_confidence REAL,
    search_tsv TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('simple', coalesce(chat_name, '') || ' ' || coalesce(sender_name, '') || ' ' || coalesce(content, ''))
    ) STORED,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_messages_archive_tsv ON messages_archive USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_messages_archive_chat_time ON messages_archive (platform, chat_id, sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_archive_owner_time ON messages_archive (owner_user_id, sent_at DESC);

CREATE TABLE IF NOT EXISTS message_digests (
    digest_id BIGSERIAL PRIMARY KEY,
    platform TEXT NOT NULL CHECK (platform IN ('signal', 'whatsapp', 'messenger')),
    chat_id TEXT NOT NULL,
    chat_name TEXT NOT NULL DEFAULT '',
    owner_user_id TEXT NOT NULL DEFAULT 'przemek',
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
    action_today BOOLEAN NOT NULL DEFAULT FALSE,
    urgency TEXT NOT NULL DEFAULT 'low',
    summary TEXT NOT NULL,
    deadline TEXT,
    source_msg_ids BIGINT[] NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_message_digests_owner_time ON message_digests (owner_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_message_digests_action ON message_digests (action_today, created_at DESC);

CREATE TABLE IF NOT EXISTS bridge_health (
    bridge_name TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    last_event_at TIMESTAMPTZ,
    last_check_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    details JSONB NOT NULL DEFAULT '{}'::jsonb
);
