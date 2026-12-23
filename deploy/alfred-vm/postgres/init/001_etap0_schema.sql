-- Alfred Etap 0 PostgreSQL schema (DESIGN.md section 4.2)
-- Biometrics live exclusively in HPS; this database never stores face/voice/body vectors.

CREATE EXTENSION IF NOT EXISTS vector;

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
    CONSTRAINT persons_full_access_owners CHECK (
        voice_access <> 'full' OR person_id IN ('przemek', 'marta')
    )
);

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

CREATE TABLE IF NOT EXISTS memory_l2 (
    session_id TEXT PRIMARY KEY,
    zone TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    participants JSONB NOT NULL DEFAULT '[]'::jsonb,
    active_topic TEXT NOT NULL DEFAULT '',
    positions JSONB NOT NULL DEFAULT '[]'::jsonb,
    rolling_summary TEXT NOT NULL DEFAULT '',
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_l2_zone_expires ON memory_l2 (zone, expires_at);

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
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_memory_l3_search_tsv ON memory_l3 USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_memory_l3_scope ON memory_l3 (scope, confirmed);

-- Seed default household profiles (DESIGN.md 4.2)
INSERT INTO persons (person_id, display_name, voice_access, relation, grammatical_gender, name_forms, address_form, greet_by_name, notify_service)
VALUES
    ('przemek', 'Przemek', 'full', 'domownik', 'm',
     '{"D":"Przemka","C":"Przemkowi","B":"Przemka","N":"Przemkiem","Ms":"Przemku","W":"Przemku"}'::jsonb,
     'ty', TRUE, 'signal:przemek'),
    ('marta', 'Marta', 'full', 'domownik', 'f',
     '{"D":"Marty","C":"Marcie","B":"Martę","N":"Martą","Ms":"Marcie","W":"Marto"}'::jsonb,
     'ty', TRUE, 'signal:marta'),
    ('romek', 'Romek', 'none', 'syn', 'm',
     '{"D":"Romka","C":"Romkowi","B":"Romka","N":"Romkiem","Ms":"Romku","W":"Romku"}'::jsonb,
     'ty', TRUE, NULL)
ON CONFLICT (person_id) DO NOTHING;
