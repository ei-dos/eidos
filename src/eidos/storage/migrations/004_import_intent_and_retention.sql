DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM source_imports) THEN
        RAISE EXCEPTION 'SOURCE_IMPORT_ACCEPTED_AT_BACKFILL_REQUIRES_REVIEW';
    END IF;
END
$$;

DROP INDEX source_imports_content_hash_per_user;

ALTER TABLE source_imports
    ADD COLUMN accepted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    ADD COLUMN retention_due_at timestamptz
        GENERATED ALWAYS AS (
            ((accepted_at AT TIME ZONE 'UTC') + INTERVAL '1 year') AT TIME ZONE 'UTC'
        ) STORED;

CREATE FUNCTION prevent_source_import_acceptance_change()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.accepted_at IS DISTINCT FROM OLD.accepted_at THEN
        RAISE EXCEPTION 'SOURCE_IMPORT_ACCEPTED_AT_IMMUTABLE';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER source_imports_acceptance_immutable
BEFORE UPDATE OF accepted_at ON source_imports
FOR EACH ROW EXECUTE FUNCTION prevent_source_import_acceptance_change();

CREATE TABLE source_import_idempotency (
    user_id text NOT NULL,
    idempotency_key_digest text NOT NULL CHECK (idempotency_key_digest ~ '^[0-9a-f]{64}$'),
    request_digest text NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
    source_import_id uuid NOT NULL,
    PRIMARY KEY (user_id, idempotency_key_digest),
    FOREIGN KEY (user_id, source_import_id)
        REFERENCES source_imports (user_id, source_import_id) ON DELETE CASCADE
);

CREATE TABLE source_import_deletion_requests (
    user_id text NOT NULL,
    source_import_id uuid NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL DEFAULT 'pending' CHECK (status = 'pending'),
    PRIMARY KEY (user_id, source_import_id),
    FOREIGN KEY (user_id, source_import_id)
        REFERENCES source_imports (user_id, source_import_id) ON DELETE CASCADE
);

CREATE FUNCTION prevent_unverified_import_deletion_completion()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.status = 'deleted' THEN
        RAISE EXCEPTION 'DELETION_EVIDENCE_REQUIRED';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER source_imports_deletion_requires_evidence
BEFORE INSERT OR UPDATE OF status ON source_imports
FOR EACH ROW EXECUTE FUNCTION prevent_unverified_import_deletion_completion();

CREATE FUNCTION restrict_source_import_updates()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF current_user = 'eidos_maintenance' THEN
        RETURN NEW;
    END IF;
    IF OLD.status IN ('deletion_pending', 'deleted')
       OR NEW.status <> 'deletion_pending'
       OR (to_jsonb(NEW) - ARRAY['status', 'accepted_at', 'retention_due_at'])
          IS DISTINCT FROM
          (to_jsonb(OLD) - ARRAY['status', 'accepted_at', 'retention_due_at']) THEN
        RAISE EXCEPTION 'SOURCE_IMPORT_UPDATE_NOT_ALLOWED';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER source_imports_restrict_updates
BEFORE UPDATE ON source_imports
FOR EACH ROW EXECUTE FUNCTION restrict_source_import_updates();

DO $$
DECLARE
    table_name text;
    row_scope text;
    row_check text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'source_imports',
        'source_import_idempotency',
        'source_import_deletion_requests',
        'messages',
        'message_content_parts',
        'extraction_runs',
        'extraction_run_inputs',
        'extraction_run_leases',
        'observation_candidates',
        'evidence_spans',
        'user_annotations',
        'user_annotation_evidence_spans'
    ] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', table_name);
        row_scope := CASE table_name
            WHEN 'source_imports' THEN
                'user_id = current_setting(''eidos.tenant_id'', true) AND ((status NOT IN (''deletion_pending'', ''deleted'') AND retention_due_at > statement_timestamp()) OR current_setting(''eidos.operation'', true) = ''deletion_fence'')'
            WHEN 'source_import_idempotency' THEN
                'user_id = current_setting(''eidos.tenant_id'', true)'
            WHEN 'source_import_deletion_requests' THEN
                'user_id = current_setting(''eidos.tenant_id'', true)'
            WHEN 'messages' THEN
                'user_id = current_setting(''eidos.tenant_id'', true) AND EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id = messages.user_id AND i.source_import_id = messages.source_import_id AND i.status NOT IN (''deletion_pending'', ''deleted'') AND i.retention_due_at > statement_timestamp())'
            WHEN 'message_content_parts' THEN
                'user_id = current_setting(''eidos.tenant_id'', true) AND EXISTS (SELECT 1 FROM messages m WHERE m.user_id = message_content_parts.user_id AND m.message_id = message_content_parts.message_id)'
            WHEN 'extraction_runs' THEN
                'user_id = current_setting(''eidos.tenant_id'', true) AND EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id = extraction_runs.user_id AND i.source_import_id = extraction_runs.source_import_id AND i.status NOT IN (''deletion_pending'', ''deleted'') AND i.retention_due_at > statement_timestamp())'
            WHEN 'extraction_run_inputs' THEN
                'user_id = current_setting(''eidos.tenant_id'', true) AND EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id = extraction_run_inputs.user_id AND i.source_import_id = extraction_run_inputs.source_import_id AND i.status NOT IN (''deletion_pending'', ''deleted'') AND i.retention_due_at > statement_timestamp())'
            WHEN 'extraction_run_leases' THEN
                'user_id = current_setting(''eidos.tenant_id'', true) AND EXISTS (SELECT 1 FROM extraction_runs r WHERE r.user_id = extraction_run_leases.user_id AND r.extraction_run_id = extraction_run_leases.extraction_run_id)'
            WHEN 'observation_candidates' THEN
                'user_id = current_setting(''eidos.tenant_id'', true) AND EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id = observation_candidates.user_id AND i.source_import_id = observation_candidates.source_import_id AND i.status NOT IN (''deletion_pending'', ''deleted'') AND i.retention_due_at > statement_timestamp())'
            WHEN 'evidence_spans' THEN
                'user_id = current_setting(''eidos.tenant_id'', true) AND EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id = evidence_spans.user_id AND i.source_import_id = evidence_spans.source_import_id AND i.status NOT IN (''deletion_pending'', ''deleted'') AND i.retention_due_at > statement_timestamp())'
            WHEN 'user_annotations' THEN
                'user_id = current_setting(''eidos.tenant_id'', true) AND EXISTS (SELECT 1 FROM observation_candidates c JOIN source_imports i ON i.user_id = c.user_id AND i.source_import_id = c.source_import_id WHERE c.user_id = user_annotations.user_id AND c.observation_candidate_id = user_annotations.observation_candidate_id AND i.status NOT IN (''deletion_pending'', ''deleted'') AND i.retention_due_at > statement_timestamp())'
            ELSE
                'user_id = current_setting(''eidos.tenant_id'', true) AND EXISTS (SELECT 1 FROM user_annotations a WHERE a.user_id = user_annotation_evidence_spans.user_id AND a.user_annotation_id = user_annotation_evidence_spans.user_annotation_id)'
        END;
        row_scope := format('current_user = ''eidos_maintenance'' OR (%s)', row_scope);
        IF table_name = 'source_imports' THEN
            row_check := format(
                'current_user = ''eidos_maintenance'' OR user_id = current_setting(''eidos.tenant_id'', true)'
            );
        ELSE
            row_check := row_scope;
        END IF;
        IF table_name = 'source_imports' THEN
            -- Separate read and update policies: the read policy hides rows
            -- after fencing, while the update policy lets the owner transition
            -- an active row to deletion_pending without permitting reassignment.
            EXECUTE format(
                'CREATE POLICY eidos_tenant_isolation ON %I FOR SELECT USING (%s)',
                table_name, row_scope
            );
            EXECUTE format(
                'CREATE POLICY eidos_tenant_update ON %I FOR UPDATE USING (%s) WITH CHECK (%s)',
                table_name,
                'current_user = ''eidos_maintenance'' OR user_id = current_setting(''eidos.tenant_id'', true)',
                'current_user = ''eidos_maintenance'' OR user_id = current_setting(''eidos.tenant_id'', true)'
            );
            EXECUTE format(
                'CREATE POLICY eidos_tenant_insert ON %I FOR INSERT WITH CHECK (%s)',
                table_name,
                'current_user = ''eidos_maintenance'' OR (user_id = current_setting(''eidos.tenant_id'', true) AND status NOT IN (''deletion_pending'', ''deleted''))'
            );
        ELSE
            EXECUTE format(
                'CREATE POLICY eidos_tenant_isolation ON %I USING (%s) WITH CHECK (%s)',
                table_name, row_scope, row_check
            );
        END IF;
    END LOOP;
END
$$;
