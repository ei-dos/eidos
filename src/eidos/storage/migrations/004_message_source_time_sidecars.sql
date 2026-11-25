-- Persist source-message timestamp provenance separately from canonical Message clocks.
CREATE TABLE message_source_time_sidecars (
    user_id text NOT NULL,
    source_import_id uuid NOT NULL,
    message_id uuid NOT NULL,
    contract_version text NOT NULL CHECK (contract_version = '1'),
    adapter_version text NOT NULL CHECK (length(adapter_version) BETWEEN 1 AND 128),
    source_field_path text[] NOT NULL,
    raw_timestamp text,
    status text NOT NULL CHECK (status IN ('present', 'missing', 'unknown', 'unparsed')),
    timezone_present boolean,
    fractional_precision integer,
    parsed_instant timestamptz,
    semantics_evidence_ref text,
    created_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (
        user_id, source_import_id, message_id, contract_version, adapter_version
    ),
    FOREIGN KEY (user_id, source_import_id)
        REFERENCES source_imports (user_id, source_import_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, message_id, source_import_id)
        REFERENCES messages (user_id, message_id, source_import_id) ON DELETE CASCADE,
    CHECK (
        cardinality(source_field_path) > 0
        AND array_position(source_field_path, NULL) IS NULL
        AND array_position(source_field_path, '') IS NULL
    ),
    CHECK (raw_timestamp IS NULL OR char_length(raw_timestamp) <= 512),
    CHECK (
        fractional_precision IS NULL
        OR fractional_precision BETWEEN 0 AND 512
    ),
    CHECK (
        semantics_evidence_ref IS NULL
        OR (
            char_length(semantics_evidence_ref) <= 2048
            AND length(btrim(semantics_evidence_ref)) > 0
        )
    ),
    CHECK (
        (status = 'present'
            AND raw_timestamp IS NOT NULL
            AND raw_timestamp <> ''
            AND timezone_present IS NOT NULL
            AND fractional_precision IS NOT NULL)
        OR (status = 'unparsed'
            AND raw_timestamp IS NOT NULL
            AND timezone_present IS NULL
            AND fractional_precision IS NULL
            AND parsed_instant IS NULL)
        OR (status IN ('missing', 'unknown')
            AND raw_timestamp IS NULL
            AND timezone_present IS NULL
            AND fractional_precision IS NULL
            AND parsed_instant IS NULL
            AND semantics_evidence_ref IS NULL)
    ),
    CHECK (
        parsed_instant IS NULL
        OR (
            timezone_present IS TRUE
            AND semantics_evidence_ref IS NOT NULL
            AND length(btrim(semantics_evidence_ref)) > 0
        )
    )
);

-- The existing database-side active-import guard fences sidecar inserts and updates.
CREATE TRIGGER message_source_time_sidecars_active_import
    BEFORE INSERT OR UPDATE ON message_source_time_sidecars
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_import();

-- Sidecar access is tenant-scoped; reads and writes are also fenced by import lifecycle.
ALTER TABLE message_source_time_sidecars ENABLE ROW LEVEL SECURITY;
ALTER TABLE message_source_time_sidecars FORCE ROW LEVEL SECURITY;

CREATE POLICY message_source_time_sidecars_active_select
    ON message_source_time_sidecars FOR SELECT
    USING (
        user_id = current_setting('eidos.tenant_id', true)
        AND EXISTS (
            SELECT 1 FROM source_imports i
            WHERE i.user_id = message_source_time_sidecars.user_id
              AND i.source_import_id = message_source_time_sidecars.source_import_id
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > transaction_timestamp()
        )
    );

CREATE POLICY message_source_time_sidecars_active_insert
    ON message_source_time_sidecars FOR INSERT
    WITH CHECK (
        user_id = current_setting('eidos.tenant_id', true)
        AND EXISTS (
            SELECT 1 FROM source_imports i
            WHERE i.user_id = message_source_time_sidecars.user_id
              AND i.source_import_id = message_source_time_sidecars.source_import_id
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > transaction_timestamp()
        )
    );

CREATE POLICY message_source_time_sidecars_active_update
    ON message_source_time_sidecars FOR UPDATE
    USING (
        user_id = current_setting('eidos.tenant_id', true)
        AND EXISTS (
            SELECT 1 FROM source_imports i
            WHERE i.user_id = message_source_time_sidecars.user_id
              AND i.source_import_id = message_source_time_sidecars.source_import_id
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > transaction_timestamp()
        )
    )
    WITH CHECK (
        user_id = current_setting('eidos.tenant_id', true)
        AND EXISTS (
            SELECT 1 FROM source_imports i
            WHERE i.user_id = message_source_time_sidecars.user_id
              AND i.source_import_id = message_source_time_sidecars.source_import_id
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > transaction_timestamp()
        )
    );

-- Tenant-owned deletion remains possible after an import is fenced so purge can proceed.
CREATE POLICY message_source_time_sidecars_tenant_delete
    ON message_source_time_sidecars FOR DELETE
    USING (user_id = current_setting('eidos.tenant_id', true));

-- The supported read surface never returns expired or deletion-pending imports.
CREATE VIEW active_message_source_time_sidecars
    WITH (security_barrier = true) AS
SELECT sidecar.*
FROM message_source_time_sidecars AS sidecar
JOIN source_imports AS source_import
  ON source_import.user_id = sidecar.user_id
 AND source_import.source_import_id = sidecar.source_import_id
WHERE sidecar.user_id = current_setting('eidos.tenant_id', true)
  AND source_import.status NOT IN ('deletion_pending', 'deleted')
  AND source_import.retention_due_at > transaction_timestamp();
