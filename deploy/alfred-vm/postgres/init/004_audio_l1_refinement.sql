-- Dual-pass STT support for permanent STRICT_LOCAL L1 transcript archive.
-- AudioGateway publishes utterance_draft (fast STT) and utterance_refined (accurate STT)
-- to Redis Streams using the same external_utterance_id; standalone L1Archiver persists both.

ALTER TABLE memory_l1
    ADD COLUMN IF NOT EXISTS external_utterance_id TEXT,
    ADD COLUMN IF NOT EXISTS text_fast TEXT,
    ADD COLUMN IF NOT EXISTS text_refined TEXT,
    ADD COLUMN IF NOT EXISTS stt_model_fast TEXT,
    ADD COLUMN IF NOT EXISTS stt_model_refined TEXT,
    ADD COLUMN IF NOT EXISTS confidence REAL,
    ADD COLUMN IF NOT EXISTS priority TEXT NOT NULL DEFAULT 'normal',
    ADD COLUMN IF NOT EXISTS node_id TEXT,
    ADD COLUMN IF NOT EXISTS audio_duration_ms INT;

CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_l1_external_uid
    ON memory_l1 (external_utterance_id)
    WHERE external_utterance_id IS NOT NULL;
