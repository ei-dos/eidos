-- Explicit tenant/import binding for v0.6 index entries. Existing v0.6 rows
-- intentionally remain unbound and therefore ineligible for query.
CREATE TABLE v06_synthetic_index_import_bindings (
    user_id text NOT NULL,
    source_import_id uuid NOT NULL,
    index_identity_id text NOT NULL,
    corpus_record_id text NOT NULL,
    source_record_id text NOT NULL,
    source_content_part_id text NOT NULL,
    canonical_message_id uuid NOT NULL,
    canonical_content_part_id uuid NOT NULL,
    binding_version smallint NOT NULL CHECK (binding_version = 1),
    bound_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (user_id, source_import_id, index_identity_id, corpus_record_id),
    UNIQUE (user_id, index_identity_id, corpus_record_id),
    FOREIGN KEY (user_id, source_import_id)
        REFERENCES source_imports (user_id, source_import_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, canonical_message_id, source_import_id)
        REFERENCES messages (user_id, message_id, source_import_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, canonical_message_id, canonical_content_part_id)
        REFERENCES message_content_parts (user_id, message_id, content_part_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, index_identity_id, corpus_record_id)
        REFERENCES v06_synthetic_index_entries (user_id, index_identity_id, corpus_record_id)
        ON DELETE CASCADE
);
CREATE INDEX v06_synthetic_index_import_bindings_lookup
    ON v06_synthetic_index_import_bindings
       (user_id, source_import_id, index_identity_id, source_record_id);

CREATE FUNCTION eidos_require_active_v06_index_binding()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    import_status text;
    import_consent_status text;
    import_retention_due_at timestamptz;
BEGIN
    SELECT status, consent_status, retention_due_at
      INTO import_status, import_consent_status, import_retention_due_at
      FROM source_imports
     WHERE user_id = NEW.user_id AND source_import_id = NEW.source_import_id
     FOR UPDATE;
    IF import_status IS NULL
       OR import_status NOT IN ('completed', 'completed_with_errors')
       OR import_consent_status <> 'verified'
       OR import_retention_due_at <= statement_timestamp() THEN
        RAISE EXCEPTION 'V06_IMPORT_BINDING_NOT_ELIGIBLE'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER v06_synthetic_index_import_bindings_active
    BEFORE INSERT OR UPDATE ON v06_synthetic_index_import_bindings
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_v06_index_binding();

DO $$
DECLARE table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'v06_synthetic_index_import_bindings'
    ] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format(
            'CREATE POLICY %I ON %I USING (user_id = current_setting(''eidos.tenant_id'', true)) WITH CHECK (user_id = current_setting(''eidos.tenant_id'', true))',
            table_name || '_tenant_scope', table_name
        );
    END LOOP;
END $$;
