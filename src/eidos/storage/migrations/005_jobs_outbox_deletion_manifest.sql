-- Durable PostgreSQL work queue and evidence-gated deletion coordination.
CREATE FUNCTION eidos_uuid_v7() RETURNS uuid LANGUAGE plpgsql VOLATILE AS $$
DECLARE
    timestamp_hex text := lpad(to_hex((extract(epoch FROM clock_timestamp()) * 1000)::bigint), 12, '0');
    random_hex text := replace(gen_random_uuid()::text, '-', '');
    variant_hex text;
    value_hex text;
BEGIN
    variant_hex := substr('89ab',
        (strpos('0123456789abcdef', substr(random_hex, 17, 1)) - 1) % 4 + 1, 1);
    value_hex := timestamp_hex || '7' || substr(random_hex, 14, 3)
        || variant_hex || substr(random_hex, 18, 15);
    RETURN (substr(value_hex, 1, 8) || '-' || substr(value_hex, 9, 4) || '-'
        || substr(value_hex, 13, 4) || '-' || substr(value_hex, 17, 4) || '-'
        || substr(value_hex, 21, 12))::uuid;
END;
$$;

CREATE TABLE conversation_jobs (
    user_id text NOT NULL,
    job_id uuid NOT NULL DEFAULT eidos_uuid_v7(),
    source_import_id uuid NOT NULL,
    conversation_id uuid,
    job_type text NOT NULL CHECK (length(job_type) BETWEEN 1 AND 128),
    job_version text NOT NULL CHECK (length(job_version) BETWEEN 1 AND 128),
    idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 1 AND 256),
    state text NOT NULL DEFAULT 'queued' CHECK (state IN
        ('queued', 'running', 'retryable_failed', 'terminal_failed', 'succeeded', 'cancelled')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 6),
    max_attempts integer NOT NULL DEFAULT 6 CHECK (max_attempts = 6),
    available_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    lease_owner text,
    lease_token uuid,
    lease_expires_at timestamptz,
    last_error_code text CHECK (last_error_code IS NULL OR last_error_code ~ '^[A-Z0-9_]{1,96}$'),
    created_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    finished_at timestamptz,
    PRIMARY KEY (user_id, job_id),
    CHECK (substring(job_id::text FROM 15 FOR 1) = '7'),
    CHECK (substring(job_id::text FROM 20 FOR 1) IN ('8', '9', 'a', 'b')),
    UNIQUE (user_id, source_import_id, idempotency_key),
    FOREIGN KEY (user_id, source_import_id)
        REFERENCES source_imports (user_id, source_import_id) ON DELETE CASCADE,
    CHECK ((state = 'running') = (lease_token IS NOT NULL AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL))
);
CREATE INDEX conversation_jobs_claimable ON conversation_jobs (user_id, available_at, created_at)
    WHERE state IN ('queued', 'retryable_failed');

CREATE TABLE job_outbox_events (
    user_id text NOT NULL,
    event_id uuid NOT NULL DEFAULT eidos_uuid_v7(),
    source_import_id uuid NOT NULL,
    job_id uuid,
    event_type text NOT NULL CHECK (event_type IN ('conversation_job_queued', 'deletion_requested')),
    idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 1 AND 256),
    created_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    available_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    delivery_attempts integer NOT NULL DEFAULT 0 CHECK (delivery_attempts >= 0),
    lease_owner text,
    lease_token uuid,
    lease_expires_at timestamptz,
    delivered_at timestamptz,
    UNIQUE (user_id, event_id),
    CHECK (substring(event_id::text FROM 15 FOR 1) = '7'),
    CHECK (substring(event_id::text FROM 20 FOR 1) IN ('8', '9', 'a', 'b')),
    UNIQUE (user_id, idempotency_key),
    FOREIGN KEY (user_id, source_import_id)
        REFERENCES source_imports (user_id, source_import_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, job_id) REFERENCES conversation_jobs (user_id, job_id) ON DELETE CASCADE,
    CHECK ((lease_token IS NULL) = (lease_owner IS NULL AND lease_expires_at IS NULL))
);
CREATE INDEX job_outbox_claimable ON job_outbox_events (user_id, available_at, created_at)
    WHERE delivered_at IS NULL;

CREATE TABLE import_deletion_steps (
    user_id text NOT NULL,
    source_import_id uuid NOT NULL,
    step_name text NOT NULL CHECK (step_name IN
        ('postgres_rows', 'live_index_cache', 'object_versions', 'provider_copies', 'backups')),
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'in_progress', 'retryable_failed', 'verified')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error_code text CHECK (last_error_code IS NULL OR last_error_code ~ '^[A-Z0-9_]{1,96}$'),
    evidence_ref text,
    result_code text CHECK (result_code IS NULL OR result_code ~ '^[A-Z0-9_]{1,96}$'),
    updated_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (user_id, source_import_id, step_name),
    FOREIGN KEY (user_id, source_import_id)
        REFERENCES source_imports (user_id, source_import_id) ON DELETE CASCADE,
    CHECK (evidence_ref IS NULL OR (length(btrim(evidence_ref)) BETWEEN 1 AND 2048)),
    CHECK (state <> 'verified' OR (evidence_ref IS NOT NULL AND result_code IS NOT NULL))
);

-- Lifecycle rows may be inspected while pending; event and manifest data are metadata only.
-- Existing imports may have been fenced before this manifest existed.
INSERT INTO import_deletion_steps (user_id, source_import_id, step_name)
SELECT i.user_id, i.source_import_id, required.step_name
FROM source_imports i
CROSS JOIN (VALUES ('postgres_rows'), ('live_index_cache'), ('object_versions'),
                   ('provider_copies'), ('backups')) AS required(step_name)
WHERE i.status = 'deletion_pending'
ON CONFLICT DO NOTHING;
INSERT INTO job_outbox_events (user_id, source_import_id, event_type, idempotency_key)
SELECT i.user_id, i.source_import_id, 'deletion_requested', 'delete:' || i.source_import_id::text
FROM source_imports i
WHERE i.status = 'deletion_pending'
ON CONFLICT (user_id, idempotency_key) DO NOTHING;

ALTER TABLE conversation_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE conversation_jobs FORCE ROW LEVEL SECURITY;
CREATE POLICY conversation_jobs_tenant ON conversation_jobs
    USING (user_id = current_setting('eidos.tenant_id', true))
    WITH CHECK (user_id = current_setting('eidos.tenant_id', true));
ALTER TABLE job_outbox_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_outbox_events FORCE ROW LEVEL SECURITY;
CREATE POLICY job_outbox_events_tenant ON job_outbox_events
    USING (user_id = current_setting('eidos.tenant_id', true))
    WITH CHECK (user_id = current_setting('eidos.tenant_id', true));
ALTER TABLE import_deletion_steps ENABLE ROW LEVEL SECURITY;
ALTER TABLE import_deletion_steps FORCE ROW LEVEL SECURITY;
CREATE POLICY import_deletion_steps_tenant ON import_deletion_steps
    USING (user_id = current_setting('eidos.tenant_id', true))
    WITH CHECK (user_id = current_setting('eidos.tenant_id', true));

CREATE FUNCTION eidos_seed_deletion_steps() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status = 'deletion_pending' AND OLD.status IS DISTINCT FROM NEW.status THEN
        INSERT INTO import_deletion_steps (user_id, source_import_id, step_name) VALUES
            (NEW.user_id, NEW.source_import_id, 'postgres_rows'),
            (NEW.user_id, NEW.source_import_id, 'live_index_cache'),
            (NEW.user_id, NEW.source_import_id, 'object_versions'),
            (NEW.user_id, NEW.source_import_id, 'provider_copies'),
            (NEW.user_id, NEW.source_import_id, 'backups')
        ON CONFLICT DO NOTHING;
        UPDATE conversation_jobs SET state = 'cancelled', lease_owner = NULL,
            lease_token = NULL, lease_expires_at = NULL, finished_at = transaction_timestamp(),
            updated_at = transaction_timestamp()
        WHERE user_id = NEW.user_id AND source_import_id = NEW.source_import_id
          AND state IN ('queued', 'retryable_failed', 'running');
        UPDATE job_outbox_events SET delivered_at = transaction_timestamp(),
            lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
        WHERE user_id = NEW.user_id AND source_import_id = NEW.source_import_id
          AND event_type = 'conversation_job_queued' AND delivered_at IS NULL;
        INSERT INTO job_outbox_events
            (user_id, source_import_id, event_type, idempotency_key)
        VALUES (NEW.user_id, NEW.source_import_id, 'deletion_requested',
            'delete:' || NEW.source_import_id::text)
        ON CONFLICT (user_id, idempotency_key) DO NOTHING;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER source_import_deletion_manifest
    AFTER UPDATE OF status ON source_imports
    FOR EACH ROW EXECUTE FUNCTION eidos_seed_deletion_steps();

CREATE OR REPLACE FUNCTION eidos_guard_import_lifecycle() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status = 'deleted' AND NEW.status <> 'deleted' THEN
        RAISE EXCEPTION 'IMPORT_LIFECYCLE_TERMINAL' USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.status = 'deletion_pending' AND NEW.status NOT IN ('deletion_pending', 'deleted') THEN
        RAISE EXCEPTION 'IMPORT_LIFECYCLE_TERMINAL' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status = 'deleted' AND OLD.status <> 'deletion_pending' THEN
        RAISE EXCEPTION 'IMPORT_LIFECYCLE_TERMINAL' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status = 'deleted' AND (
        (SELECT count(*) FROM import_deletion_steps s
         WHERE s.user_id = OLD.user_id AND s.source_import_id = OLD.source_import_id) <> 5
        OR EXISTS (
        SELECT 1 FROM import_deletion_steps s
        WHERE s.user_id = OLD.user_id AND s.source_import_id = OLD.source_import_id
          AND (s.state <> 'verified' OR s.evidence_ref IS NULL OR s.result_code IS NULL)
        )
    ) THEN
        RAISE EXCEPTION 'DELETION_EVIDENCE_INCOMPLETE' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.accepted_at IS DISTINCT FROM OLD.accepted_at THEN
        RAISE EXCEPTION 'IMPORT_ACCEPTED_AT_IMMUTABLE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
