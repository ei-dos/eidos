-- Versioned view selection and rebuildable snapshot metadata. Source evidence
-- remains in the existing canonical import/message/evidence tables.
CREATE TABLE tenant_import_selections (
    user_id text PRIMARY KEY REFERENCES tenant_lifecycle_controls(user_id) ON DELETE CASCADE,
    selection_version bigint NOT NULL DEFAULT 0 CHECK (selection_version >= 0),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE tenant_import_selection_members (
    user_id text NOT NULL,
    source_import_id uuid NOT NULL,
    PRIMARY KEY (user_id, source_import_id),
    FOREIGN KEY (user_id) REFERENCES tenant_import_selections(user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, source_import_id) REFERENCES source_imports(user_id, source_import_id) ON DELETE CASCADE
);

CREATE TABLE tenant_import_selection_requests (
    user_id text NOT NULL REFERENCES tenant_lifecycle_controls(user_id) ON DELETE CASCADE,
    idempotency_key_digest text NOT NULL CHECK (idempotency_key_digest ~ '^[0-9a-f]{64}$'),
    payload_digest text NOT NULL CHECK (payload_digest ~ '^[0-9a-f]{64}$'),
    result_status text NOT NULL CHECK (result_status IN ('updating','completed','failed')),
    result_selection_version bigint NOT NULL CHECK (result_selection_version >= 0),
    result_snapshot_version bigint NOT NULL CHECK (result_snapshot_version >= 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (user_id, idempotency_key_digest)
);

CREATE TABLE tenant_aggregation_snapshots (
    user_id text NOT NULL REFERENCES tenant_lifecycle_controls(user_id) ON DELETE CASCADE,
    snapshot_version bigint NOT NULL CHECK (snapshot_version > 0),
    selection_version bigint NOT NULL CHECK (selection_version >= 0),
    selected_import_ids uuid[] NOT NULL,
    state text NOT NULL CHECK (state IN ('updating','completed','failed')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (user_id, snapshot_version),
    UNIQUE (user_id, selection_version)
);

CREATE TABLE tenant_aggregation_outbox (
    user_id text NOT NULL,
    snapshot_version bigint NOT NULL,
    selection_version bigint NOT NULL,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 6),
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_owner text,
    lease_token uuid,
    lease_expires_at timestamptz,
    delivered_at timestamptz,
    PRIMARY KEY (user_id, snapshot_version),
    FOREIGN KEY (user_id, snapshot_version)
        REFERENCES tenant_aggregation_snapshots(user_id, snapshot_version) ON DELETE CASCADE,
    CHECK ((lease_token IS NULL) = (lease_owner IS NULL AND lease_expires_at IS NULL))
);
CREATE INDEX tenant_aggregation_outbox_claimable
    ON tenant_aggregation_outbox (user_id, available_at)
    WHERE delivered_at IS NULL;

DO $$
DECLARE table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'tenant_import_selections', 'tenant_import_selection_members',
        'tenant_import_selection_requests', 'tenant_aggregation_snapshots',
        'tenant_aggregation_outbox'
    ] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format('CREATE POLICY %I ON %I USING (user_id = current_setting(''eidos.tenant_id'', true)) WITH CHECK (user_id = current_setting(''eidos.tenant_id'', true))',
            table_name || '_tenant_scope', table_name);
    END LOOP;
END $$;

CREATE FUNCTION eidos_auto_include_terminal_import() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE new_selection_version bigint;
DECLARE new_snapshot_version bigint;
DECLARE selected_ids uuid[];
BEGIN
    IF NEW.status NOT IN ('completed', 'completed_with_errors')
       OR OLD.status IS DISTINCT FROM 'processing'
       OR NEW.consent_status <> 'verified'
       OR NEW.retention_due_at <= clock_timestamp()
       OR NOT EXISTS (
            SELECT 1
            FROM observation_candidates c
            JOIN evidence_spans e ON e.user_id = c.user_id
                AND e.source_import_id = c.source_import_id
                AND e.observation_candidate_id = c.observation_candidate_id
            JOIN messages m ON m.user_id = e.user_id
                AND m.source_import_id = e.source_import_id
                AND m.message_id = e.message_id
            WHERE c.user_id = NEW.user_id
              AND c.source_import_id = NEW.source_import_id
              AND c.candidate_status = 'evidence_validated'
              AND e.validation_status = 'valid'
              AND e.attribution_status = 'direct_evidence'
              AND e.label_verification = 'verified'
              AND m.role = 'user'
       ) THEN
        RETURN NEW;
    END IF;

    INSERT INTO tenant_import_selections (user_id) VALUES (NEW.user_id)
        ON CONFLICT (user_id) DO NOTHING;
    PERFORM 1 FROM tenant_import_selections WHERE user_id = NEW.user_id FOR UPDATE;
    INSERT INTO tenant_import_selection_members (user_id, source_import_id)
        VALUES (NEW.user_id, NEW.source_import_id) ON CONFLICT DO NOTHING;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;

    UPDATE tenant_import_selections
       SET selection_version = selection_version + 1, updated_at = clock_timestamp()
     WHERE user_id = NEW.user_id RETURNING selection_version INTO new_selection_version;
    SELECT COALESCE(MAX(snapshot_version), 0) + 1 INTO new_snapshot_version
      FROM tenant_aggregation_snapshots WHERE user_id = NEW.user_id;
    SELECT COALESCE(array_agg(m.source_import_id ORDER BY m.source_import_id), ARRAY[]::uuid[])
      INTO selected_ids
      FROM tenant_import_selection_members m
      JOIN source_imports i ON i.user_id = m.user_id AND i.source_import_id = m.source_import_id
     WHERE m.user_id = NEW.user_id
       AND i.status IN ('completed', 'completed_with_errors')
       AND i.consent_status = 'verified'
       AND i.retention_due_at > clock_timestamp();
    INSERT INTO tenant_aggregation_snapshots
        (user_id, snapshot_version, selection_version, selected_import_ids, state)
        VALUES (NEW.user_id, new_snapshot_version, new_selection_version, selected_ids, 'updating');
    INSERT INTO tenant_aggregation_outbox (user_id, snapshot_version, selection_version)
        VALUES (NEW.user_id, new_snapshot_version, new_selection_version);
    RETURN NEW;
END;
$$;
CREATE TRIGGER source_import_auto_include_terminal
    AFTER UPDATE OF status ON source_imports
    FOR EACH ROW EXECUTE FUNCTION eidos_auto_include_terminal_import();

CREATE FUNCTION eidos_fence_deleting_import_from_selection() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE new_selection_version bigint;
DECLARE new_snapshot_version bigint;
DECLARE selected_ids uuid[];
DECLARE member_removed boolean;
BEGIN
    IF NEW.status NOT IN ('deletion_pending', 'deleted')
       OR OLD.status IS NOT DISTINCT FROM NEW.status THEN
        RETURN NEW;
    END IF;
    DELETE FROM tenant_import_selection_members
     WHERE user_id = NEW.user_id AND source_import_id = NEW.source_import_id;
    member_removed := FOUND;
    UPDATE tenant_aggregation_snapshots s
       SET selected_import_ids = array_remove(s.selected_import_ids, NEW.source_import_id),
           state = 'failed'
     WHERE s.user_id = NEW.user_id AND NEW.source_import_id = ANY(s.selected_import_ids);
    UPDATE tenant_aggregation_outbox o
       SET delivered_at = clock_timestamp(), lease_owner = NULL, lease_token = NULL,
           lease_expires_at = NULL
      FROM tenant_aggregation_snapshots s
     WHERE s.user_id = NEW.user_id AND s.state = 'failed'
       AND o.user_id = s.user_id AND o.snapshot_version = s.snapshot_version
       AND o.delivered_at IS NULL;
    DELETE FROM tenant_import_selection_requests WHERE user_id = NEW.user_id;
    IF NOT member_removed THEN
        RETURN NEW;
    END IF;

    UPDATE tenant_import_selections
       SET selection_version = selection_version + 1, updated_at = clock_timestamp()
     WHERE user_id = NEW.user_id RETURNING selection_version INTO new_selection_version;
    SELECT COALESCE(MAX(snapshot_version), 0) + 1 INTO new_snapshot_version
      FROM tenant_aggregation_snapshots WHERE user_id = NEW.user_id;
    SELECT COALESCE(array_agg(m.source_import_id ORDER BY m.source_import_id), ARRAY[]::uuid[])
      INTO selected_ids
      FROM tenant_import_selection_members m
      JOIN source_imports i ON i.user_id = m.user_id AND i.source_import_id = m.source_import_id
     WHERE m.user_id = NEW.user_id
       AND i.status IN ('completed', 'completed_with_errors')
       AND i.consent_status = 'verified'
       AND i.retention_due_at > clock_timestamp();
    INSERT INTO tenant_aggregation_snapshots
        (user_id, snapshot_version, selection_version, selected_import_ids, state)
        VALUES (NEW.user_id, new_snapshot_version, new_selection_version, selected_ids, 'updating');
    INSERT INTO tenant_aggregation_outbox (user_id, snapshot_version, selection_version)
        VALUES (NEW.user_id, new_snapshot_version, new_selection_version);
    RETURN NEW;
END;
$$;
CREATE TRIGGER source_import_fence_selection_on_delete
    AFTER UPDATE OF status ON source_imports
    FOR EACH ROW EXECUTE FUNCTION eidos_fence_deleting_import_from_selection();
