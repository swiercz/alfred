-- Permanent retention for L2 (no forced expiration), Knowledge Graph tables,
-- dreaming jobs (nightly + weekly 90-day lookback), and nightly Gemma router training queue.

ALTER TABLE memory_l2 ALTER COLUMN expires_at DROP NOT NULL;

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

CREATE TABLE IF NOT EXISTS kb_jobs (
    job_id BIGSERIAL PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('nightly', 'weekly', 'monthly')),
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
