-- Hybrid semantic + full-text search (pgvector 1024-dim + GIN search_tsv via RRF).
-- 1024 dimensions match existing memory_l3 schema, BGE-M3, and HashingPolishEmbedder.

ALTER TABLE memory_l3
    ADD COLUMN IF NOT EXISTS embedding vector(1024);

ALTER TABLE memory_l2
    DROP COLUMN IF EXISTS embedding,
    ADD COLUMN IF NOT EXISTS embedding vector(1024);

CREATE INDEX IF NOT EXISTS idx_memory_l3_embedding_hnsw
    ON memory_l3 USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS idx_memory_l2_embedding_hnsw
    ON memory_l2 USING hnsw (embedding vector_cosine_ops);
