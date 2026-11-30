-- Tenant-scoped storage for conditional synthetic index metadata and postings.
-- Exact source text/term strings are not persisted; only hashes and locators.
CREATE TABLE v06_synthetic_index_generations (
    user_id text NOT NULL REFERENCES tenant_lifecycle_controls(user_id) ON DELETE CASCADE,
    index_identity_id text NOT NULL,
    index_identity_sha256 text NOT NULL CHECK (index_identity_sha256 ~ '^[0-9a-f]{64}$'),
    manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    source_release_ref_id text NOT NULL,
    corpus_manifest_sha256 text NOT NULL CHECK (corpus_manifest_sha256 ~ '^[0-9a-f]{64}$'),
    lineage_manifest_sha256 text NOT NULL CHECK (lineage_manifest_sha256 ~ '^[0-9a-f]{64}$'),
    index_ref_id text NOT NULL,
    index_config_ref_id text NOT NULL,
    index_config_sha256 text NOT NULL CHECK (index_config_sha256 ~ '^[0-9a-f]{64}$'),
    candidate_status text NOT NULL CHECK (candidate_status = 'synthetic_conditional'),
    preparation_status text NOT NULL CHECK (preparation_status = 'PREPARATION_ONLY'),
    runnable boolean NOT NULL CHECK (runnable = false),
    active boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (user_id, index_identity_id)
);
CREATE UNIQUE INDEX v06_synthetic_index_one_active_per_ref
    ON v06_synthetic_index_generations (user_id, index_ref_id)
    WHERE active;

CREATE TABLE v06_synthetic_index_entries (
    user_id text NOT NULL,
    index_identity_id text NOT NULL,
    term_sha256 text NOT NULL CHECK (term_sha256 ~ '^[0-9a-f]{64}$'),
    corpus_record_id text NOT NULL,
    source_record_id text NOT NULL,
    conversation_group_id text NOT NULL,
    message_id text NOT NULL,
    content_part_id text NOT NULL,
    role text NOT NULL,
    message_ordinal integer NOT NULL CHECK (message_ordinal >= 0),
    start_offset integer NOT NULL CHECK (start_offset >= 0),
    end_offset integer NOT NULL CHECK (end_offset > start_offset),
    source_text_sha256 text NOT NULL CHECK (source_text_sha256 ~ '^[0-9a-f]{64}$'),
    span_sha256 text NOT NULL CHECK (span_sha256 ~ '^[0-9a-f]{64}$'),
    source_time text,
    source_time_status text NOT NULL CHECK (source_time_status IN ('provided', 'unknown')),
    PRIMARY KEY (user_id, index_identity_id, corpus_record_id),
    FOREIGN KEY (user_id, index_identity_id)
        REFERENCES v06_synthetic_index_generations(user_id, index_identity_id)
        ON DELETE CASCADE,
    CHECK ((source_time_status = 'unknown' AND source_time IS NULL)
        OR (source_time_status = 'provided' AND source_time IS NOT NULL))
);
CREATE INDEX v06_synthetic_index_entries_active_lookup
    ON v06_synthetic_index_entries (user_id, index_identity_id, term_sha256);
CREATE INDEX v06_synthetic_index_entries_source
    ON v06_synthetic_index_entries (user_id, source_record_id);

CREATE TABLE v06_synthetic_index_source_tombstones (
    user_id text NOT NULL REFERENCES tenant_lifecycle_controls(user_id) ON DELETE CASCADE,
    source_record_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (user_id, source_record_id)
);

DO $$
DECLARE table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'v06_synthetic_index_generations',
        'v06_synthetic_index_entries',
        'v06_synthetic_index_source_tombstones'
    ] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format(
            'CREATE POLICY %I ON %I USING (user_id = current_setting(''eidos.tenant_id'', true)) WITH CHECK (user_id = current_setting(''eidos.tenant_id'', true))',
            table_name || '_tenant_scope', table_name
        );
    END LOOP;
END $$;
