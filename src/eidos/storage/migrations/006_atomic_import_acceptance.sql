-- Atomic import acceptance metadata and content-free job outcome summaries.
ALTER TABLE conversation_jobs
    ALTER COLUMN conversation_id TYPE text USING conversation_id::text;
ALTER TABLE conversation_jobs
    ADD CONSTRAINT conversation_jobs_conversation_id_shape
    CHECK (conversation_id IS NULL OR length(conversation_id) BETWEEN 1 AND 256);
ALTER TABLE conversation_jobs
    ADD CONSTRAINT conversation_jobs_import_job_identity
    UNIQUE (user_id, source_import_id, job_id);

CREATE TABLE import_job_outcomes (
    user_id text NOT NULL,
    source_import_id uuid NOT NULL,
    job_id uuid NOT NULL,
    accepted_count integer NOT NULL DEFAULT 0 CHECK (accepted_count >= 0),
    rejected_count integer NOT NULL DEFAULT 0 CHECK (rejected_count >= 0),
    unsupported_count integer NOT NULL DEFAULT 0 CHECK (unsupported_count >= 0),
    quarantined_count integer NOT NULL DEFAULT 0 CHECK (quarantined_count >= 0),
    safe_error_categories text[] NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (user_id, job_id),
    FOREIGN KEY (user_id, source_import_id)
        REFERENCES source_imports (user_id, source_import_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, source_import_id, job_id)
        REFERENCES conversation_jobs (user_id, source_import_id, job_id) ON DELETE CASCADE,
    CHECK (array_position(safe_error_categories, NULL) IS NULL),
    CHECK (safe_error_categories <@ ARRAY[
        'input_validation', 'unsupported_content', 'schema_validation', 'consent',
        'storage', 'transient_infrastructure', 'permanent_processing'
    ]::text[])
);
CREATE INDEX import_job_outcomes_by_import
    ON import_job_outcomes (user_id, source_import_id, job_id);

-- Make status aggregates available for jobs created before this migration.
INSERT INTO import_job_outcomes (user_id, source_import_id, job_id)
SELECT user_id, source_import_id, job_id FROM conversation_jobs
ON CONFLICT (user_id, job_id) DO NOTHING;

ALTER TABLE import_job_outcomes ENABLE ROW LEVEL SECURITY;
ALTER TABLE import_job_outcomes FORCE ROW LEVEL SECURITY;
CREATE POLICY import_job_outcomes_tenant ON import_job_outcomes
    USING (user_id = current_setting('eidos.tenant_id', true))
    WITH CHECK (user_id = current_setting('eidos.tenant_id', true));

CREATE FUNCTION eidos_require_active_import_job_outcome() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_status text;
    current_retention_due_at timestamptz;
BEGIN
    SELECT status, retention_due_at INTO current_status, current_retention_due_at
    FROM source_imports
    WHERE user_id = NEW.user_id AND source_import_id = NEW.source_import_id
    FOR UPDATE;
    IF current_status IS NULL OR current_status IN ('deletion_pending', 'deleted')
       OR current_retention_due_at <= statement_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER import_job_outcomes_active_import
    BEFORE INSERT OR UPDATE ON import_job_outcomes
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_import_job_outcome();
