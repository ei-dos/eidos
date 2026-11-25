CREATE TABLE tenant_lifecycle_controls (
    user_id text PRIMARY KEY,
    lifecycle_epoch bigint NOT NULL DEFAULT 1 CHECK (lifecycle_epoch >= 1),
    data_disabled boolean NOT NULL DEFAULT false,
    deletion_operation_id uuid,
    deletion_key_digest text,
    deletion_request_digest text,
    reactivation_key_digest text,
    reactivation_request_digest text,
    reactivation_consent_id uuid,
    reactivation_consent_version text,
    reactivation_consent_scopes jsonb,
    reactivation_consent_recorded_at timestamptz,
    deletion_state text NOT NULL DEFAULT 'active' CHECK (deletion_state IN ('active','pending')),
    created_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    CHECK (deletion_state <> 'pending' OR (data_disabled AND deletion_operation_id IS NOT NULL
        AND deletion_key_digest IS NOT NULL AND deletion_request_digest IS NOT NULL)),
    CHECK ((reactivation_key_digest IS NULL) = (reactivation_request_digest IS NULL)),
    CHECK ((reactivation_consent_id IS NULL) = (reactivation_key_digest IS NULL)),
    CHECK ((reactivation_consent_version IS NULL) = (reactivation_consent_id IS NULL)),
    CHECK ((reactivation_consent_scopes IS NULL) = (reactivation_consent_id IS NULL)),
    CHECK ((reactivation_consent_recorded_at IS NULL) = (reactivation_consent_id IS NULL)),
    CHECK (reactivation_consent_scopes IS NULL OR jsonb_typeof(reactivation_consent_scopes) = 'array')
);

CREATE TABLE tenant_deletion_store_proofs (
    user_id text NOT NULL REFERENCES tenant_lifecycle_controls(user_id),
    store_name text NOT NULL CHECK (store_name IN
        ('postgres_rows','live_index_cache','object_versions','provider_copies','backups')),
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','in_progress','retryable_failed','verified')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    evidence_ref text CHECK (evidence_ref IS NULL OR evidence_ref ~ '^evidence:[a-z_]{1,32}:[A-Za-z0-9_-]{1,96}$'),
    result_code text CHECK (result_code IS NULL OR result_code IN ('PURGED','NOT_FOUND','PENDING','RETRYABLE_FAILURE')),
    updated_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (user_id, store_name),
    CHECK (state <> 'verified' OR (evidence_ref IS NOT NULL AND result_code IS NOT NULL))
);

CREATE FUNCTION eidos_guard_tenant_delete_fence() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.data_disabled AND NOT NEW.data_disabled THEN
        IF NEW.lifecycle_epoch <> OLD.lifecycle_epoch + 1 OR NEW.deletion_state <> 'active'
           OR NEW.deletion_operation_id IS NOT NULL OR NEW.deletion_key_digest IS NOT NULL
           OR NEW.deletion_request_digest IS NOT NULL
           OR NEW.reactivation_key_digest IS NULL OR NEW.reactivation_request_digest IS NULL
           OR NEW.reactivation_consent_id IS NULL OR NEW.reactivation_consent_version IS NULL
           OR NEW.reactivation_consent_scopes IS NULL OR NEW.reactivation_consent_recorded_at IS NULL THEN
            RAISE EXCEPTION 'TENANT_REACTIVATION_REQUIRES_NEW_EPOCH' USING ERRCODE='check_violation';
        END IF;
    ELSIF NEW.lifecycle_epoch <> OLD.lifecycle_epoch THEN
        RAISE EXCEPTION 'TENANT_LIFECYCLE_EPOCH_IMMUTABLE' USING ERRCODE='check_violation';
    END IF;
    IF NOT OLD.data_disabled AND NEW.data_disabled THEN
        NEW.reactivation_key_digest := NULL;
        NEW.reactivation_request_digest := NULL;
        NEW.reactivation_consent_id := NULL;
        NEW.reactivation_consent_version := NULL;
        NEW.reactivation_consent_scopes := NULL;
        NEW.reactivation_consent_recorded_at := NULL;
    END IF;
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END;
$$;
CREATE TRIGGER tenant_delete_fence_guard BEFORE UPDATE ON tenant_lifecycle_controls
    FOR EACH ROW EXECUTE FUNCTION eidos_guard_tenant_delete_fence();

CREATE FUNCTION eidos_require_tenant_active_write() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    active_tenant boolean;
    deletion_transition boolean := current_setting('eidos.tenant_delete_transition', true) = 'on';
BEGIN
    SELECT NOT data_disabled INTO active_tenant FROM tenant_lifecycle_controls
     WHERE user_id=NEW.user_id FOR UPDATE;
    IF active_tenant IS DISTINCT FROM true THEN
        IF NOT deletion_transition THEN
            RAISE EXCEPTION 'TENANT_DATA_DISABLED' USING ERRCODE='check_violation';
        END IF;
        IF TG_TABLE_NAME = 'source_imports' THEN
            IF TG_OP = 'UPDATE' AND NEW.status='deletion_pending'
               AND OLD.status NOT IN ('deletion_pending','deleted')
               AND NEW.consent_status = OLD.consent_status THEN RETURN NEW; END IF;
            IF TG_OP = 'UPDATE' AND OLD.status='deletion_pending' AND NEW.status='deleted'
               AND NEW.consent_status = OLD.consent_status
               AND (SELECT count(*) FROM import_deletion_steps s
                    WHERE s.user_id=NEW.user_id AND s.source_import_id=NEW.source_import_id) = 5
               AND NOT EXISTS (SELECT 1 FROM import_deletion_steps s
                    WHERE s.user_id=NEW.user_id AND s.source_import_id=NEW.source_import_id
                      AND (s.state <> 'verified' OR s.evidence_ref IS NULL OR s.result_code IS NULL))
               THEN RETURN NEW; END IF;
        ELSIF TG_TABLE_NAME = 'conversation_jobs' THEN
            IF TG_OP = 'UPDATE' AND NEW.state='cancelled'
               AND OLD.state IN ('queued','retryable_failed','running')
               AND NEW.lease_token IS NULL AND NEW.lease_owner IS NULL AND NEW.lease_expires_at IS NULL THEN
                RETURN NEW;
            END IF;
        ELSIF TG_TABLE_NAME = 'import_deletion_steps' THEN
            IF TG_OP = 'UPDATE' AND NEW.state IN ('in_progress','retryable_failed','verified')
               AND NEW.attempts = OLD.attempts + 1 THEN RETURN NEW; END IF;
        ELSIF TG_TABLE_NAME = 'job_outbox_events' THEN
            IF (TG_OP = 'INSERT' AND NEW.event_type='deletion_requested')
               OR (TG_OP = 'UPDATE' AND (
                   (NEW.delivered_at IS NOT NULL AND NEW.event_type='deletion_requested')
                   OR (NEW.event_type='deletion_requested'
                       AND NEW.delivered_at IS NULL
                       AND NEW.lease_owner IS NOT NULL AND NEW.lease_token IS NOT NULL
                       AND NEW.lease_expires_at IS NOT NULL
                       AND NEW.delivery_attempts = OLD.delivery_attempts + 1)
               )) THEN
                RETURN NEW;
            END IF;
        END IF;
        RAISE EXCEPTION 'TENANT_DATA_DISABLED' USING ERRCODE='check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION eidos_block_pending_control_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.data_disabled AND OLD.deletion_state='pending' THEN
        RAISE EXCEPTION 'TENANT_DELETE_PENDING' USING ERRCODE='check_violation';
    END IF;
    RETURN OLD;
END;
$$;
CREATE TRIGGER tenant_control_no_delete BEFORE DELETE ON tenant_lifecycle_controls
    FOR EACH ROW EXECUTE FUNCTION eidos_block_pending_control_delete();

CREATE TRIGGER source_imports_tenant_fence BEFORE INSERT OR UPDATE ON source_imports
    FOR EACH ROW EXECUTE FUNCTION eidos_require_tenant_active_write();
CREATE TRIGGER conversation_jobs_tenant_fence BEFORE INSERT OR UPDATE ON conversation_jobs
    FOR EACH ROW EXECUTE FUNCTION eidos_require_tenant_active_write();
CREATE TRIGGER job_outbox_events_tenant_fence BEFORE INSERT OR UPDATE ON job_outbox_events
    FOR EACH ROW EXECUTE FUNCTION eidos_require_tenant_active_write();

-- Replace the legacy cascade acknowledgement with the M3 narrow exception:
-- stale queued-event delivery is never acknowledged after deletion begins.
CREATE OR REPLACE FUNCTION eidos_seed_deletion_steps() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status = 'deletion_pending' AND OLD.status IS DISTINCT FROM NEW.status THEN
        INSERT INTO import_deletion_steps (user_id, source_import_id, step_name) VALUES
            (NEW.user_id, NEW.source_import_id, 'postgres_rows'),
            (NEW.user_id, NEW.source_import_id, 'live_index_cache'),
            (NEW.user_id, NEW.source_import_id, 'object_versions'),
            (NEW.user_id, NEW.source_import_id, 'provider_copies'),
            (NEW.user_id, NEW.source_import_id, 'backups') ON CONFLICT DO NOTHING;
        UPDATE conversation_jobs SET state='cancelled', lease_owner=NULL, lease_token=NULL,
            lease_expires_at=NULL, finished_at=transaction_timestamp(), updated_at=transaction_timestamp()
        WHERE user_id=NEW.user_id AND source_import_id=NEW.source_import_id
          AND state IN ('queued','retryable_failed','running');
        INSERT INTO job_outbox_events (user_id, source_import_id, event_type, idempotency_key)
        VALUES (NEW.user_id, NEW.source_import_id, 'deletion_requested', 'delete:' || NEW.source_import_id::text)
        ON CONFLICT (user_id, idempotency_key) DO NOTHING;
    END IF;
    RETURN NEW;
END;
$$;


DO $$
DECLARE table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'messages','message_content_parts','message_source_time_sidecars','extraction_runs',
        'extraction_run_inputs','observation_candidates','evidence_spans','user_annotations',
        'user_annotation_evidence_spans','import_quarantine_records','import_job_outcomes'
    ] LOOP
        EXECUTE format('CREATE TRIGGER %I BEFORE INSERT OR UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION eidos_require_tenant_active_write()',
            table_name || '_tenant_fence', table_name);
    END LOOP;
END;
$$;

INSERT INTO tenant_lifecycle_controls(user_id)
SELECT DISTINCT user_id FROM source_imports ON CONFLICT DO NOTHING;

UPDATE tenant_lifecycle_controls c SET data_disabled=true, deletion_state='pending',
    deletion_operation_id=eidos_uuid_v7(), deletion_key_digest=repeat('0',64),
    deletion_request_digest=repeat('0',64)
WHERE EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id=c.user_id
              AND i.status='deletion_pending');

INSERT INTO tenant_deletion_store_proofs(user_id,store_name)
SELECT c.user_id,s.name FROM tenant_lifecycle_controls c CROSS JOIN
(VALUES ('postgres_rows'),('live_index_cache'),('object_versions'),('provider_copies'),('backups')) s(name)
WHERE c.deletion_state='pending' ON CONFLICT DO NOTHING;

-- Complete the tenant fence for every tenant discovered during backfill. Keep
-- terminal imports terminal; active imports receive the normal per-import
-- deletion manifest through the lifecycle trigger.
UPDATE source_imports i SET status='deletion_pending'
FROM tenant_lifecycle_controls c
WHERE c.user_id=i.user_id AND c.deletion_state='pending'
  AND i.status NOT IN ('deletion_pending','deleted');

INSERT INTO import_deletion_steps (user_id,source_import_id,step_name)
SELECT i.user_id,i.source_import_id,s.name
FROM source_imports i JOIN tenant_lifecycle_controls c USING (user_id)
CROSS JOIN (VALUES ('postgres_rows'),('live_index_cache'),('object_versions'),('provider_copies'),('backups')) s(name)
WHERE c.deletion_state='pending' AND i.status='deletion_pending'
ON CONFLICT DO NOTHING;

INSERT INTO source_import_deletion_requests (user_id,source_import_id,reason)
SELECT i.user_id,i.source_import_id,'user_requested'
FROM source_imports i JOIN tenant_lifecycle_controls c USING (user_id)
WHERE c.deletion_state='pending'
ON CONFLICT (user_id,source_import_id) DO NOTHING;

UPDATE conversation_jobs j SET state='cancelled',lease_owner=NULL,lease_token=NULL,
    lease_expires_at=NULL,finished_at=clock_timestamp(),updated_at=clock_timestamp()
FROM tenant_lifecycle_controls c
WHERE c.user_id=j.user_id AND c.deletion_state='pending'
  AND j.state IN ('queued','retryable_failed','running');

-- Preserve import lifecycle immutability while giving the fenced cleanup worker
-- a path to finish an import after all five verified deletion steps are present.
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
        IF current_setting('eidos.tenant_delete_transition', true) = 'on' THEN
            RAISE EXCEPTION 'TENANT_DATA_DISABLED' USING ERRCODE = 'check_violation';
        END IF;
        RAISE EXCEPTION 'DELETION_EVIDENCE_INCOMPLETE' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.accepted_at IS DISTINCT FROM OLD.accepted_at THEN
        RAISE EXCEPTION 'IMPORT_ACCEPTED_AT_IMMUTABLE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
