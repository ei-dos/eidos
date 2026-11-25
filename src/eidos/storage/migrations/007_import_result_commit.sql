-- Content-free quarantine metadata for unsupported synthetic message records.
CREATE TABLE import_quarantine_records (
    user_id text NOT NULL,
    quarantine_id uuid NOT NULL DEFAULT eidos_uuid_v7(),
    source_import_id uuid NOT NULL,
    conversation_id text NOT NULL CHECK (length(conversation_id) BETWEEN 1 AND 256),
    source_record_index integer NOT NULL CHECK (source_record_index >= 0),
    locator_parser_version text NOT NULL CHECK (length(locator_parser_version) BETWEEN 1 AND 128),
    original_role text NOT NULL CHECK (length(original_role) BETWEEN 1 AND 128),
    reason text NOT NULL CHECK (reason IN ('unsupported_content_part')),
    unsupported_type text NOT NULL CHECK (length(unsupported_type) BETWEEN 1 AND 128),
    unsupported_count integer NOT NULL CHECK (unsupported_count >= 1),
    created_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY (user_id, quarantine_id),
    UNIQUE (user_id, source_import_id, conversation_id, source_record_index),
    FOREIGN KEY (user_id, source_import_id)
        REFERENCES source_imports (user_id, source_import_id) ON DELETE CASCADE
);
ALTER TABLE import_quarantine_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE import_quarantine_records FORCE ROW LEVEL SECURITY;
CREATE POLICY import_quarantine_records_tenant ON import_quarantine_records
    USING (user_id = current_setting('eidos.tenant_id', true))
    WITH CHECK (user_id = current_setting('eidos.tenant_id', true));

CREATE FUNCTION eidos_require_active_quarantine_import() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_status text;
    current_consent text;
    retention_due timestamptz;
BEGIN
    SELECT status, consent_status, retention_due_at
      INTO current_status, current_consent, retention_due
      FROM source_imports
     WHERE user_id = NEW.user_id AND source_import_id = NEW.source_import_id
     FOR UPDATE;
    IF current_status <> 'processing' OR current_consent <> 'verified'
       OR retention_due <= clock_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER import_quarantine_records_active_import
    BEFORE INSERT ON import_quarantine_records
    FOR EACH ROW EXECUTE FUNCTION eidos_require_active_quarantine_import();

CREATE FUNCTION eidos_guard_import_terminal_status() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status IN ('completed', 'completed_with_errors', 'failed', 'cancelled')
       AND NEW.status IS DISTINCT FROM OLD.status THEN
        RAISE EXCEPTION 'IMPORT_STATUS_TERMINAL' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status IN ('completed', 'completed_with_errors')
       AND OLD.status <> 'processing' THEN
        RAISE EXCEPTION 'IMPORT_NOT_PROCESSING' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER source_import_terminal_status_guard
    BEFORE UPDATE OF status ON source_imports
    FOR EACH ROW EXECUTE FUNCTION eidos_guard_import_terminal_status();
