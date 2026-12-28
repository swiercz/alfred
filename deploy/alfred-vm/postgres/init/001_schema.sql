-- Alfred Canonical PostgreSQL 17 + pgvector Schema (squashed from migrations 001..011)
-- Biometrics live exclusively in HPS; this database never stores face/voice/body vectors.
-- Fully idempotent (safe to re-apply with CREATE ... IF NOT EXISTS / ON CONFLICT DO NOTHING).

CREATE EXTENSION IF NOT EXISTS vector;

-- ============================================================================
-- 1. Household Persons & Resident Profiles (DESIGN.md 4.2)
-- ============================================================================

CREATE TABLE IF NOT EXISTS persons (
    person_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    voice_access TEXT NOT NULL CHECK (voice_access IN ('none', 'basic', 'full')),
    relation TEXT NOT NULL,
    grammatical_gender TEXT NOT NULL CHECK (grammatical_gender IN ('m', 'f')),
    name_forms JSONB NOT NULL DEFAULT '{}'::jsonb,
    address_form TEXT NOT NULL DEFAULT 'ty' CHECK (address_form IN ('ty', 'pan', 'pani')),
    greet_by_name BOOLEAN NOT NULL DEFAULT TRUE,
    notify_service TEXT,
    phone_number TEXT,
    phone_numbers TEXT[] NOT NULL DEFAULT '{}',
    signal_id TEXT,
    whatsapp_ids TEXT[] NOT NULL DEFAULT '{}',
    messenger_ids TEXT[] NOT NULL DEFAULT '{}',
    messenger_names TEXT[] NOT NULL DEFAULT '{}',
    aliases TEXT[] NOT NULL DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT '',
    CONSTRAINT persons_full_access_owners CHECK (
        voice_access <> 'full' OR person_id IN ('przemek', 'marta')
    )
);

INSERT INTO persons (
    person_id, display_name, voice_access, relation, grammatical_gender,
    name_forms, address_form, greet_by_name, notify_service,
    phone_number, phone_numbers, signal_id
)
VALUES
    ('przemek', 'Przemek', 'full', 'domownik', 'm',
     '{"D":"Przemka","C":"Przemkowi","B":"Przemka","N":"Przemkiem","Ms":"Przemku","W":"Przemku"}'::jsonb,
     'ty', TRUE, 'signal:przemek', '+48665763670', ARRAY['+48665763670'], '+48665763670'),
    ('marta', 'Marta', 'full', 'domownik', 'f',
     '{"D":"Marty","C":"Marcie","B":"Martę","N":"Martą","Ms":"Marcie","W":"Marto"}'::jsonb,
     'ty', TRUE, 'signal:marta', '+48517459221', ARRAY['+48517459221'], '+48517459221'),
    ('romek', 'Romek', 'none', 'syn', 'm',
     '{"D":"Romka","C":"Romkowi","B":"Romka","N":"Romkiem","Ms":"Romku","W":"Romku"}'::jsonb,
     'ty', TRUE, NULL, NULL, '{}', NULL)
ON CONFLICT (person_id) DO NOTHING;

-- ============================================================================
-- 2. Security, Cloud Egress & HA Action Audit Logs
-- ============================================================================

CREATE TABLE IF NOT EXISTS vault_access_log (
    id BIGSERIAL PRIMARY KEY,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    owner_id TEXT NOT NULL,
    record_type TEXT NOT NULL CHECK (record_type IN ('fact', 'expense', 'gift_idea')),
    record_id BIGINT NOT NULL,
    accessor TEXT NOT NULL,
    purpose TEXT NOT NULL,
    channel TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vault_access_log_owner_ts ON vault_access_log (owner_id, ts DESC);

CREATE TABLE IF NOT EXISTS egress_log (
    id BIGSERIAL PRIMARY KEY,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    destination TEXT NOT NULL,
    model TEXT NOT NULL,
    purpose TEXT NOT NULL,
    bytes INTEGER NOT NULL DEFAULT 0,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    blocked BOOLEAN NOT NULL DEFAULT FALSE,
    block_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_egress_log_ts ON egress_log (ts DESC);

CREATE TABLE IF NOT EXISTS actions_log (
    id BIGSERIAL PRIMARY KEY,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    requester_person_id TEXT,
    channel TEXT NOT NULL,
    tool TEXT NOT NULL,
    params_redacted JSONB NOT NULL DEFAULT '{}'::jsonb,
    result TEXT NOT NULL,
    blocked BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_actions_log_ts ON actions_log (ts DESC);

-- ============================================================================
-- 3. Memory L1 — Permanent Raw Transcript Archive (Dual-Pass STT + Visibility)
-- ============================================================================

CREATE TABLE IF NOT EXISTS memory_l1 (
    utterance_id BIGSERIAL PRIMARY KEY,
    zone TEXT NOT NULL,
    speaker TEXT NOT NULL,
    text TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    session_id TEXT,
    external_utterance_id TEXT,
    text_fast TEXT,
    text_refined TEXT,
    stt_model_fast TEXT,
    stt_model_refined TEXT,
    confidence REAL,
    priority TEXT NOT NULL DEFAULT 'normal',
    node_id TEXT,
    audio_duration_ms INT,
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD'
        CONSTRAINT memory_l1_scope_check CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta')),
    flags TEXT[] NOT NULL DEFAULT '{}',
    hidden_from TEXT[] NOT NULL DEFAULT '{}',
    search_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED
);
CREATE INDEX IF NOT EXISTS idx_memory_l1_zone_ts ON memory_l1 (zone, ts DESC);
CREATE INDEX IF NOT EXISTS idx_memory_l1_scope_ts ON memory_l1 (scope, ts DESC);
CREATE INDEX IF NOT EXISTS idx_memory_l1_search_tsv ON memory_l1 USING GIN (search_tsv);
CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_l1_external_uid
    ON memory_l1 (external_utterance_id) WHERE external_utterance_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_memory_l1_session_id
    ON memory_l1 (session_id) WHERE session_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_memory_l1_unlinked
    ON memory_l1 (zone, ts ASC) WHERE session_id IS NULL;

-- ============================================================================
-- 4. Memory L2 — Permanent Conversation Threads (Hybrid FTS + 1024-dim HNSW)
-- ============================================================================

CREATE TABLE IF NOT EXISTS memory_l2 (
    session_id TEXT PRIMARY KEY,
    zone TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD'
        CONSTRAINT memory_l2_scope_check CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta')),
    flags TEXT[] NOT NULL DEFAULT '{}',
    hidden_from TEXT[] NOT NULL DEFAULT '{}',
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    participants JSONB NOT NULL DEFAULT '[]'::jsonb,
    active_topic TEXT NOT NULL DEFAULT '',
    positions JSONB NOT NULL DEFAULT '[]'::jsonb,
    rolling_summary TEXT NOT NULL DEFAULT '',
    expires_at TIMESTAMPTZ,
    embedding VECTOR(1024),
    search_tsv TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('simple', coalesce(active_topic, '') || ' ' || coalesce(rolling_summary, ''))
    ) STORED,
    consolidated_at TIMESTAMPTZ,
    deep_consolidated_at TIMESTAMPTZ,
    needs_recompress BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_memory_l2_zone_expires ON memory_l2 (zone, expires_at);
CREATE INDEX IF NOT EXISTS idx_memory_l2_scope_updated ON memory_l2 (scope, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_l2_search_tsv ON memory_l2 USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_memory_l2_embedding_hnsw ON memory_l2 USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_memory_l2_pending_l3 ON memory_l2 (updated_at ASC) WHERE consolidated_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_memory_l2_needs_recompress ON memory_l2 (updated_at ASC) WHERE needs_recompress = TRUE;

-- ============================================================================
-- 5. Memory L3 — Long-Term Facts & M:N L2 -> L3 Provenance Lineage
-- ============================================================================

CREATE TABLE IF NOT EXISTS memory_l3 (
    fact_id BIGSERIAL PRIMARY KEY,
    scope TEXT NOT NULL CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta')),
    flags TEXT[] NOT NULL DEFAULT '{}',
    known_to TEXT[] NOT NULL DEFAULT '{}',
    hidden_from TEXT[] NOT NULL DEFAULT '{}',
    owner_id TEXT NOT NULL,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    source TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    confirmed BOOLEAN NOT NULL DEFAULT FALSE,
    search_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED,
    embedding VECTOR(1024),
    fact_date DATE,
    fact_date_source TEXT NOT NULL DEFAULT 'source'
        CHECK (fact_date_source IN ('semantic', 'source', 'manual', 'created')),
    source_occurred_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_memory_l3_search_tsv ON memory_l3 USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_memory_l3_scope ON memory_l3 (scope, confirmed);
CREATE INDEX IF NOT EXISTS idx_memory_l3_fact_date ON memory_l3 (fact_date DESC NULLS LAST, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_l3_embedding_hnsw ON memory_l3 USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS memory_l3_sources (
    fact_id BIGINT NOT NULL REFERENCES memory_l3(fact_id) ON DELETE CASCADE,
    l2_session_id TEXT NOT NULL REFERENCES memory_l2(session_id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL DEFAULT 'extracted'
        CHECK (relation_type IN ('extracted', 'corroborated', 'updated')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (fact_id, l2_session_id, relation_type)
);
CREATE INDEX IF NOT EXISTS idx_memory_l3_sources_l2 ON memory_l3_sources (l2_session_id);
CREATE INDEX IF NOT EXISTS idx_memory_l3_sources_fact ON memory_l3_sources (fact_id);

-- ============================================================================
-- 6. Knowledge Graph (Entities & Directed Relations)
-- ============================================================================

CREATE TABLE IF NOT EXISTS kg_entities (
    entity_id BIGSERIAL PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('person', 'place', 'event', 'object', 'organization', 'topic')),
    name TEXT NOT NULL,
    aliases TEXT[] NOT NULL DEFAULT '{}',
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (kind, name)
);

CREATE TABLE IF NOT EXISTS kg_relations (
    relation_id BIGSERIAL PRIMARY KEY,
    subject_name TEXT NOT NULL,
    predicate TEXT NOT NULL,
    object_name TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
    created_by TEXT NOT NULL DEFAULT 'gemma',
    confirmed BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (subject_name, predicate, object_name)
);

CREATE TABLE IF NOT EXISTS kg_entity_links (
    entity_id BIGINT NOT NULL REFERENCES kg_entities(entity_id) ON DELETE CASCADE,
    target_type TEXT NOT NULL CHECK (target_type IN ('l3', 'l2')),
    target_id TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD'
        CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (entity_id, target_type, target_id)
);
CREATE INDEX IF NOT EXISTS idx_kg_entity_links_target ON kg_entity_links (target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_kg_entity_links_scope ON kg_entity_links (scope, entity_id);

CREATE TABLE IF NOT EXISTS kg_duplicate_ignores (
    entity_a_id BIGINT NOT NULL REFERENCES kg_entities(entity_id) ON DELETE CASCADE,
    entity_b_id BIGINT NOT NULL REFERENCES kg_entities(entity_id) ON DELETE CASCADE,
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (entity_a_id, entity_b_id),
    CHECK (entity_a_id < entity_b_id)
);

-- ============================================================================
-- 7. Dreaming Jobs & Adaptive Query Router Self-Training
-- ============================================================================

CREATE TABLE IF NOT EXISTS kb_jobs (
    job_id BIGSERIAL PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('hourly', 'nightly', 'weekly', 'manual')),
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,
    lookback_days INTEGER NOT NULL DEFAULT 1,
    stats JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'running'
);

CREATE TABLE IF NOT EXISTS router_training_queue (
    id BIGSERIAL PRIMARY KEY,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    query_text TEXT NOT NULL,
    predicted_label TEXT NOT NULL,
    confidence REAL NOT NULL,
    processed BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_router_queue_pending ON router_training_queue (processed, ts);

CREATE TABLE IF NOT EXISTS router_training_examples (
    id BIGSERIAL PRIMARY KEY,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    query_text TEXT NOT NULL,
    label TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'gemma'
);

-- ============================================================================
-- 8. Unified Read-Only Chat Archives, Gemma Digests, Scope Overrides & Health
-- ============================================================================

CREATE TABLE IF NOT EXISTS messages_archive (
    msg_id BIGSERIAL PRIMARY KEY,
    platform TEXT NOT NULL CHECK (platform IN ('signal', 'whatsapp', 'messenger')),
    external_event_id TEXT NOT NULL UNIQUE,
    chat_id TEXT NOT NULL,
    canonical_chat_id TEXT,
    remote_msg_id TEXT,
    content_hash TEXT,
    seen_by_owners TEXT[] NOT NULL DEFAULT '{}',
    chat_name TEXT NOT NULL DEFAULT '',
    is_group BOOLEAN NOT NULL DEFAULT FALSE,
    sender_name TEXT NOT NULL DEFAULT '',
    sender_id TEXT,
    sender_person_id TEXT REFERENCES persons(person_id) ON DELETE SET NULL,
    owner_user_id TEXT NOT NULL DEFAULT 'przemek',
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
    flags TEXT[] NOT NULL DEFAULT '{}',
    kind TEXT NOT NULL DEFAULT 'text' CHECK (kind IN ('text', 'voice', 'image', 'video', 'file')),
    content TEXT NOT NULL,
    media_url TEXT,
    media_mime TEXT,
    asr_confidence REAL,
    compressed_to_l2 BOOLEAN NOT NULL DEFAULT FALSE,
    l2_session_id TEXT,
    search_tsv TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('simple', coalesce(chat_name, '') || ' ' || coalesce(sender_name, '') || ' ' || coalesce(content, ''))
    ) STORED,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_messages_archive_tsv ON messages_archive USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_messages_archive_chat_time ON messages_archive (platform, chat_id, sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_archive_owner_time ON messages_archive (owner_user_id, sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_archive_canonical_chat ON messages_archive (platform, canonical_chat_id, sent_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_archive_platform_remote_msg ON messages_archive (platform, remote_msg_id) WHERE remote_msg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_messages_archive_dedup_hash ON messages_archive (platform, canonical_chat_id, content_hash, sent_at);
CREATE INDEX IF NOT EXISTS idx_messages_archive_sender_person ON messages_archive (sender_person_id) WHERE sender_person_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_messages_archive_uncompressed
    ON messages_archive (platform, chat_id, sent_at) WHERE NOT compressed_to_l2;
CREATE INDEX IF NOT EXISTS idx_messages_archive_l2_session
    ON messages_archive (l2_session_id, sent_at DESC) WHERE l2_session_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS message_digests (
    digest_id BIGSERIAL PRIMARY KEY,
    platform TEXT NOT NULL CHECK (platform IN ('signal', 'whatsapp', 'messenger')),
    chat_id TEXT NOT NULL,
    chat_name TEXT NOT NULL DEFAULT '',
    is_group BOOLEAN,
    owner_user_id TEXT NOT NULL DEFAULT 'przemek',
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
    flags TEXT[] NOT NULL DEFAULT '{}',
    action_today BOOLEAN NOT NULL DEFAULT FALSE,
    urgency TEXT NOT NULL DEFAULT 'low',
    summary TEXT NOT NULL,
    deadline TEXT,
    source_msg_ids BIGINT[] NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'done', 'dismissed', 'expired', 'snoozed')),
    recurrence TEXT NOT NULL DEFAULT 'none'
        CHECK (recurrence IN ('none', 'daily', 'weekly', 'monthly', 'yearly')),
    expires_at TIMESTAMPTZ,
    snoozed_until TIMESTAMPTZ,
    source_latest_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_message_digests_owner_time ON message_digests (owner_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_message_digests_action ON message_digests (action_today, status, expires_at, created_at DESC);

CREATE TABLE IF NOT EXISTS chat_scope_overrides (
    platform TEXT NOT NULL CHECK (platform IN ('signal', 'whatsapp', 'messenger')),
    chat_id TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (platform, chat_id)
);

CREATE TABLE IF NOT EXISTS ignored_chats (
    platform TEXT NOT NULL CHECK (platform IN ('signal', 'whatsapp', 'messenger')),
    chat_id TEXT NOT NULL,
    canonical_chat_id TEXT,
    room_id TEXT,
    chat_name TEXT NOT NULL DEFAULT '',
    is_group BOOLEAN NOT NULL DEFAULT FALSE,
    owner_user_id TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (platform, chat_id)
);
CREATE INDEX IF NOT EXISTS idx_ignored_chats_canon
    ON ignored_chats (platform, canonical_chat_id) WHERE canonical_chat_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_ignored_chats_room
    ON ignored_chats (platform, room_id) WHERE room_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS bridge_health (
    bridge_name TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    last_event_at TIMESTAMPTZ,
    last_check_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    details JSONB NOT NULL DEFAULT '{}'::jsonb
);

-- ============================================================================
-- 9. Proactive Notification Broker & Urgent Reminders / Meetings (DESIGN 3.3.M)
-- ============================================================================

CREATE TABLE IF NOT EXISTS notifications (
    notification_id BIGSERIAL PRIMARY KEY,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    source TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'normal'
        CHECK (severity IN ('info', 'normal', 'urgent', 'critical')),
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    recipient_person_id TEXT NOT NULL DEFAULT 'household',
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD'
        CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta')),
    flags TEXT[] NOT NULL DEFAULT '{}',
    desired_channel TEXT NOT NULL DEFAULT 'voice',
    channel TEXT NOT NULL,
    fallback_reason TEXT,
    house_mode TEXT,
    zone TEXT,
    dedup_key TEXT,
    status TEXT NOT NULL DEFAULT 'sent'
        CHECK (status IN ('queued', 'sent', 'dry_run', 'failed', 'suppressed')),
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    sent_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_notifications_ts ON notifications (ts DESC);
CREATE INDEX IF NOT EXISTS idx_notifications_dedup ON notifications (dedup_key, ts DESC) WHERE dedup_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_notifications_recipient ON notifications (recipient_person_id, ts DESC);

CREATE TABLE IF NOT EXISTS proactive_reminders (
    reminder_id BIGSERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    due_at TIMESTAMPTZ NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    travel_minutes INTEGER,
    lead_minutes INTEGER NOT NULL DEFAULT 15,
    recipient_person_id TEXT NOT NULL DEFAULT 'household'
        CHECK (recipient_person_id IN ('przemek', 'marta', 'household')),
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD'
        CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta')),
    flags TEXT[] NOT NULL DEFAULT '{}',
    severity TEXT NOT NULL DEFAULT 'urgent'
        CHECK (severity IN ('info', 'normal', 'urgent', 'critical')),
    source TEXT NOT NULL DEFAULT 'manual',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'prep_sent', 'notified', 'done', 'dismissed', 'expired')),
    recurrence TEXT NOT NULL DEFAULT 'none'
        CHECK (recurrence IN ('none', 'daily', 'weekly', 'monthly', 'yearly')),
    expires_at TIMESTAMPTZ,
    snoozed_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    notified_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_proactive_reminders_due ON proactive_reminders (status, due_at ASC);

-- ============================================================================
-- 10. Sentiment Analysis (100% Local: Home Voice L1 + Chat Archives + Reports)
-- ============================================================================

CREATE TABLE IF NOT EXISTS sentiment_threads (
    thread_id BIGSERIAL PRIMARY KEY,
    thread_key TEXT NOT NULL UNIQUE,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('l1', 'message')),
    category TEXT NOT NULL CHECK (category IN ('residents_dm', 'home_voice', 'group_chats', 'other_dm')),
    platform TEXT NOT NULL DEFAULT 'voice',
    chat_id TEXT NOT NULL DEFAULT '',
    canonical_chat_id TEXT NOT NULL DEFAULT '',
    chat_name TEXT NOT NULL DEFAULT '',
    is_group BOOLEAN NOT NULL DEFAULT FALSE,
    l2_session_id TEXT,
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD'
        CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta')),
    started_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ NOT NULL,
    turn_count INTEGER NOT NULL DEFAULT 1,
    message_count INTEGER NOT NULL DEFAULT 1,
    participants JSONB NOT NULL DEFAULT '[]'::jsonb,
    participant_ids TEXT[] NOT NULL DEFAULT '{}',
    score DOUBLE PRECISION NOT NULL,
    label TEXT NOT NULL CHECK (label IN ('positive', 'neutral', 'negative')),
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.70,
    opening_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    closing_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    arc TEXT NOT NULL DEFAULT 'steady_neutral',
    emotions TEXT[] NOT NULL DEFAULT '{}',
    topic TEXT NOT NULL DEFAULT '',
    dialogue_preview TEXT NOT NULL DEFAULT '',
    context_note TEXT NOT NULL DEFAULT '',
    first_source_id BIGINT NOT NULL DEFAULT 0,
    last_source_id BIGINT NOT NULL DEFAULT 0,
    analyzer TEXT NOT NULL DEFAULT 'e5+lexicon+thread',
    manual_override BOOLEAN NOT NULL DEFAULT FALSE,
    manual_note TEXT NOT NULL DEFAULT '',
    manual_updated_at TIMESTAMPTZ,
    analyzed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_sentiment_threads_ended ON sentiment_threads (ended_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentiment_threads_cat_ended ON sentiment_threads (category, ended_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentiment_threads_scope ON sentiment_threads (scope, ended_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentiment_threads_chat ON sentiment_threads (chat_id, ended_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentiment_threads_part ON sentiment_threads USING GIN (participant_ids);

CREATE TABLE IF NOT EXISTS sentiment_records (
    sentiment_id BIGSERIAL PRIMARY KEY,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('l1', 'message')),
    source_id BIGINT NOT NULL,
    thread_key TEXT,
    category TEXT NOT NULL CHECK (category IN ('residents_dm', 'home_voice', 'group_chats', 'other_dm')),
    platform TEXT NOT NULL DEFAULT 'voice',
    chat_id TEXT NOT NULL DEFAULT '',
    chat_name TEXT NOT NULL DEFAULT '',
    is_group BOOLEAN NOT NULL DEFAULT FALSE,
    speaker_id TEXT,
    speaker_name TEXT NOT NULL DEFAULT '?',
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD'
        CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta')),
    occurred_at TIMESTAMPTZ NOT NULL,
    score DOUBLE PRECISION NOT NULL,
    raw_score DOUBLE PRECISION,
    context_adjusted BOOLEAN NOT NULL DEFAULT FALSE,
    label TEXT NOT NULL CHECK (label IN ('positive', 'neutral', 'negative')),
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.65,
    emotions TEXT[] NOT NULL DEFAULT '{}',
    excerpt TEXT NOT NULL DEFAULT '',
    analyzer TEXT NOT NULL DEFAULT 'e5+lexicon+thread',
    manual_override BOOLEAN NOT NULL DEFAULT FALSE,
    manual_note TEXT NOT NULL DEFAULT '',
    manual_updated_at TIMESTAMPTZ,
    analyzed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source_kind, source_id)
);
CREATE INDEX IF NOT EXISTS idx_sentiment_occurred ON sentiment_records (occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentiment_cat_occ ON sentiment_records (category, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentiment_scope ON sentiment_records (scope, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentiment_thread_occ ON sentiment_records (thread_key, occurred_at ASC);

CREATE TABLE IF NOT EXISTS sentiment_reports (
    report_id BIGSERIAL PRIMARY KEY,
    filter_key TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'all',
    platform TEXT,
    chat_id TEXT,
    speaker_id TEXT,
    days INTEGER NOT NULL DEFAULT 30,
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD',
    sample_count INTEGER NOT NULL DEFAULT 0,
    avg_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    headline TEXT NOT NULL DEFAULT '',
    atmosphere_label TEXT NOT NULL DEFAULT '',
    narrative TEXT NOT NULL DEFAULT '',
    highlights_pos JSONB NOT NULL DEFAULT '[]'::jsonb,
    tension_sources JSONB NOT NULL DEFAULT '[]'::jsonb,
    dynamics TEXT NOT NULL DEFAULT '',
    recommendations JSONB NOT NULL DEFAULT '[]'::jsonb,
    model_used TEXT NOT NULL DEFAULT 'gemma-4-12b',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_sentiment_reports_key ON sentiment_reports (filter_key, created_at DESC);

CREATE TABLE IF NOT EXISTS sentiment_training_examples (
    example_id BIGSERIAL PRIMARY KEY,
    text_sample TEXT NOT NULL,
    label TEXT NOT NULL CHECK (label IN ('positive', 'neutral', 'negative')),
    score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    emotions TEXT[] NOT NULL DEFAULT '{}',
    category TEXT NOT NULL DEFAULT 'all',
    source TEXT NOT NULL DEFAULT 'manual',
    source_ref TEXT UNIQUE,
    note TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_sentiment_train_label ON sentiment_training_examples (label, created_at DESC);

-- =============================================================================
-- MULTI-CALENDAR INTEGRATIONS (Google Calendar API R/W + ICS feeds)
-- =============================================================================

CREATE TABLE IF NOT EXISTS calendar_accounts (
    account_id SERIAL PRIMARY KEY,
    provider TEXT NOT NULL DEFAULT 'google' CHECK (provider IN ('google')),
    auth_type TEXT NOT NULL DEFAULT 'oauth2' CHECK (auth_type IN ('oauth2', 'service_account')),
    label TEXT NOT NULL,
    owner_id TEXT NOT NULL DEFAULT 'household' CHECK (owner_id IN ('household', 'przemek', 'marta')),
    email TEXT NOT NULL DEFAULT '',
    credentials_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'connected', 'error')),
    last_error TEXT NOT NULL DEFAULT '',
    last_sync_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS calendar_sources (
    calendar_id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('ics', 'google')),
    category TEXT NOT NULL DEFAULT 'shared' CHECK (category IN ('shared', 'private', 'work', 'family')),
    owner_id TEXT NOT NULL DEFAULT 'household' CHECK (owner_id IN ('household', 'przemek', 'marta')),
    scope TEXT NOT NULL DEFAULT 'HOUSEHOLD' CHECK (scope IN ('HOUSEHOLD', 'PRIVATE:przemek', 'PRIVATE:marta')),
    access_mode TEXT NOT NULL DEFAULT 'read_only' CHECK (access_mode IN ('read_only', 'read_write')),
    is_work_busy BOOLEAN NOT NULL DEFAULT FALSE,
    is_default_write BOOLEAN NOT NULL DEFAULT FALSE,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    color TEXT NOT NULL DEFAULT '#3b82f6',
    ics_url TEXT NOT NULL DEFAULT '',
    account_id INTEGER REFERENCES calendar_accounts(account_id) ON DELETE CASCADE,
    google_calendar_id TEXT NOT NULL DEFAULT '',
    timezone TEXT NOT NULL DEFAULT 'Europe/Warsaw',
    last_sync_at TIMESTAMPTZ,
    last_error TEXT NOT NULL DEFAULT '',
    events_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_calendar_sources_scope ON calendar_sources (scope, enabled);
CREATE INDEX IF NOT EXISTS idx_calendar_sources_account ON calendar_sources (account_id);

-- Performance indexes (messages archive, L1/L2/L3, KG, sentiment, kb_jobs, expenses)
CREATE INDEX IF NOT EXISTS idx_messages_archive_sent_at ON messages_archive (sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_archive_scope_sent ON messages_archive (scope, sent_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_archive_sender_person ON messages_archive (sender_person_id, platform) WHERE sender_person_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_memory_l2_zone_updated ON memory_l2 (zone, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_l2_unembedded ON memory_l2 (updated_at DESC) WHERE embedding IS NULL;
CREATE INDEX IF NOT EXISTS idx_memory_l3_unembedded ON memory_l3 (fact_id) WHERE embedding IS NULL;
CREATE INDEX IF NOT EXISTS idx_memory_l3_unconfirmed ON memory_l3 (created_at DESC) WHERE confirmed = FALSE;
CREATE INDEX IF NOT EXISTS idx_memory_l1_ts ON memory_l1 (ts DESC);
CREATE INDEX IF NOT EXISTS idx_memory_l1_speaker_ts ON memory_l1 (speaker, ts DESC);
CREATE INDEX IF NOT EXISTS idx_sentiment_records_chat_time ON sentiment_records (chat_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_sentiment_records_speaker_time ON sentiment_records (speaker_id, occurred_at DESC) WHERE speaker_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_sentiment_records_src_thread ON sentiment_records (source_kind, source_id) WHERE thread_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_kg_entities_scope ON kg_entities (scope);
CREATE INDEX IF NOT EXISTS idx_kg_relations_object ON kg_relations (object_name);
CREATE INDEX IF NOT EXISTS idx_kg_relations_scope ON kg_relations (scope);
CREATE INDEX IF NOT EXISTS idx_kb_jobs_kind_started ON kb_jobs (kind, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_expenses_paid_by_date ON expenses (paid_by, expense_date DESC);
