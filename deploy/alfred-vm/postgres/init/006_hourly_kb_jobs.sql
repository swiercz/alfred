-- Allow 'hourly' daytime L3 consolidation jobs in kb_jobs alongside 'nightly', 'weekly', 'manual'.

ALTER TABLE kb_jobs
    DROP CONSTRAINT IF EXISTS kb_jobs_kind_check;

ALTER TABLE kb_jobs
    ADD CONSTRAINT kb_jobs_kind_check
    CHECK (kind IN ('hourly', 'nightly', 'weekly', 'manual'));
