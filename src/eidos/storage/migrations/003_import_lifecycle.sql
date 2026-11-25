-- Request-key idempotency and a storage-owned lifecycle for source imports.
DROP INDEX IF EXISTS source_imports_content_hash_per_user;

ALTER TABLE source_imports
    ADD COLUMN accepted_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    ADD COLUMN retention_due_at timestamptz GENERATED ALWAYS AS
        (((accepted_at AT TIME ZONE 'UTC') + interval '1 year') AT TIME ZONE 'UTC') STORED;

CREATE TABLE source_import_intents (
    user_id text NOT NULL,
    route text NOT NULL CHECK (length(route) > 0),
    idempotency_key_digest text NOT NULL CHECK (idempotency_key_digest ~ '^[0-9a-f]{64}$'),
    payload_digest text NOT NULL CHECK (payload_digest ~ '^[0-9a-f]{64}$'),
    source_import_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (user_id, route, idempotency_key_digest),
    FOREIGN KEY (user_id, source_import_id)
        REFERENCES source_imports (user_id, source_import_id) ON DELETE CASCADE
);

CREATE TABLE source_import_deletion_requests (
    user_id text NOT NULL,
    source_import_id uuid NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    reason text NOT NULL CHECK (reason IN ('user_requested', 'consent_revoked', 'retention_expired')),
    PRIMARY KEY (user_id, source_import_id),
    FOREIGN KEY (user_id, source_import_id)
        REFERENCES source_imports (user_id, source_import_id) ON DELETE CASCADE
);

CREATE INDEX source_imports_retention_due
    ON source_imports (retention_due_at) WHERE status NOT IN ('deletion_pending', 'deleted');

-- A pending or deleted import cannot return to active processing states.
CREATE FUNCTION eidos_guard_import_lifecycle() RETURNS trigger LANGUAGE plpgsql AS $$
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
    IF NEW.accepted_at IS DISTINCT FROM OLD.accepted_at THEN
        RAISE EXCEPTION 'IMPORT_ACCEPTED_AT_IMMUTABLE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER source_import_lifecycle_guard
    BEFORE UPDATE ON source_imports
    FOR EACH ROW EXECUTE FUNCTION eidos_guard_import_lifecycle();

-- Child writes are fenced in the database, including writes from workers.
CREATE FUNCTION eidos_require_active_import() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_status text;
    current_retention_due_at timestamptz;
BEGIN
    SELECT status, retention_due_at INTO current_status, current_retention_due_at FROM source_imports
    WHERE user_id = NEW.user_id AND source_import_id = NEW.source_import_id
    FOR UPDATE;
    IF current_status IS NULL OR current_status IN ('deletion_pending', 'deleted')
       OR current_retention_due_at <= transaction_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER messages_active_import BEFORE INSERT OR UPDATE ON messages
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_import();
CREATE TRIGGER extraction_runs_active_import BEFORE INSERT OR UPDATE ON extraction_runs
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_import();
CREATE TRIGGER observation_candidates_active_import BEFORE INSERT OR UPDATE ON observation_candidates
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_import();
CREATE TRIGGER evidence_spans_active_import BEFORE INSERT OR UPDATE ON evidence_spans
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_import();

CREATE FUNCTION eidos_require_active_message_import() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_status text;
    current_retention_due_at timestamptz;
BEGIN
    SELECT i.status, i.retention_due_at INTO current_status, current_retention_due_at
    FROM messages m JOIN source_imports i
      ON i.user_id = m.user_id AND i.source_import_id = m.source_import_id
    WHERE m.user_id = NEW.user_id AND m.message_id = NEW.message_id
    FOR UPDATE OF i;
    IF current_status IS NULL OR current_status IN ('deletion_pending', 'deleted')
       OR current_retention_due_at <= transaction_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER message_parts_active_import BEFORE INSERT OR UPDATE ON message_content_parts
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_message_import();

CREATE TRIGGER extraction_inputs_active_import BEFORE INSERT OR UPDATE ON extraction_run_inputs
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_import();

CREATE FUNCTION eidos_require_active_annotation() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_status text;
    current_retention_due_at timestamptz;
BEGIN
    SELECT i.status, i.retention_due_at INTO current_status, current_retention_due_at
    FROM observation_candidates c JOIN source_imports i
      ON i.user_id = c.user_id AND i.source_import_id = c.source_import_id
    WHERE c.user_id = NEW.user_id
      AND c.observation_candidate_id = NEW.observation_candidate_id
    FOR UPDATE OF i;
    IF current_status IS NULL OR current_status IN ('deletion_pending', 'deleted')
       OR current_retention_due_at <= transaction_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER user_annotations_active_import BEFORE INSERT OR UPDATE ON user_annotations
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_annotation();

CREATE FUNCTION eidos_require_active_annotation_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_status text;
    current_retention_due_at timestamptz;
BEGIN
    SELECT i.status, i.retention_due_at INTO current_status, current_retention_due_at
    FROM user_annotations a
    JOIN observation_candidates c
      ON c.user_id = a.user_id AND c.observation_candidate_id = a.observation_candidate_id
    JOIN source_imports i ON i.user_id = c.user_id AND i.source_import_id = c.source_import_id
    WHERE a.user_id = NEW.user_id AND a.user_annotation_id = NEW.user_annotation_id
    FOR UPDATE OF i;
    IF current_status IS NULL OR current_status IN ('deletion_pending', 'deleted')
       OR current_retention_due_at <= transaction_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER annotation_evidence_active_import BEFORE INSERT OR UPDATE ON user_annotation_evidence_spans
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_annotation_evidence();
