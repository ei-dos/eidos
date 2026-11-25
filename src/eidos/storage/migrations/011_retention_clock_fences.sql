-- Use wall-clock time after any row-lock wait when enforcing import retention.
CREATE OR REPLACE FUNCTION eidos_require_active_import() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_status text;
    current_retention_due_at timestamptz;
BEGIN
    SELECT status, retention_due_at INTO current_status, current_retention_due_at
    FROM source_imports
    WHERE user_id = NEW.user_id AND source_import_id = NEW.source_import_id
    FOR UPDATE;
    IF current_status IS NULL OR current_status IN ('deletion_pending', 'deleted')
       OR current_retention_due_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION eidos_require_active_message_import() RETURNS trigger LANGUAGE plpgsql AS $$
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
       OR current_retention_due_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION eidos_require_active_annotation() RETURNS trigger LANGUAGE plpgsql AS $$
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
       OR current_retention_due_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION eidos_require_active_annotation_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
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
       OR current_retention_due_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION eidos_require_active_source_time_import()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_status text;
    current_retention_due_at timestamptz;
BEGIN
    SELECT status, retention_due_at
      INTO current_status, current_retention_due_at
      FROM source_imports
     WHERE user_id = NEW.user_id AND source_import_id = NEW.source_import_id
     FOR UPDATE;
    IF current_status IS NULL
       OR current_status IN ('deletion_pending', 'deleted')
       OR current_retention_due_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION eidos_require_active_import_job_outcome() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_status text;
    current_retention_due_at timestamptz;
BEGIN
    SELECT status, retention_due_at INTO current_status, current_retention_due_at
    FROM source_imports
    WHERE user_id = NEW.user_id AND source_import_id = NEW.source_import_id
    FOR UPDATE;
    IF current_status IS NULL OR current_status IN ('deletion_pending', 'deleted')
       OR current_retention_due_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'IMPORT_NOT_ACTIVE' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

DROP POLICY message_source_time_sidecars_active_select ON message_source_time_sidecars;
CREATE POLICY message_source_time_sidecars_active_select
    ON message_source_time_sidecars FOR SELECT
    USING (
        user_id = current_setting('eidos.tenant_id', true)
        AND EXISTS (
            SELECT 1 FROM source_imports i
            WHERE i.user_id = message_source_time_sidecars.user_id
              AND i.source_import_id = message_source_time_sidecars.source_import_id
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > clock_timestamp()
        )
    );

DROP POLICY message_source_time_sidecars_active_insert ON message_source_time_sidecars;
CREATE POLICY message_source_time_sidecars_active_insert
    ON message_source_time_sidecars FOR INSERT
    WITH CHECK (
        user_id = current_setting('eidos.tenant_id', true)
        AND EXISTS (
            SELECT 1 FROM source_imports i
            WHERE i.user_id = message_source_time_sidecars.user_id
              AND i.source_import_id = message_source_time_sidecars.source_import_id
              AND i.status NOT IN ('deletion_pending', 'deleted')
              AND i.retention_due_at > clock_timestamp()
        )
    );

CREATE OR REPLACE VIEW active_message_source_time_sidecars
    WITH (security_barrier = true) AS
SELECT sidecar.*
FROM message_source_time_sidecars AS sidecar
JOIN source_imports AS source_import
  ON source_import.user_id = sidecar.user_id
 AND source_import.source_import_id = sidecar.source_import_id
WHERE sidecar.user_id = current_setting('eidos.tenant_id', true)
  AND source_import.status NOT IN ('deletion_pending', 'deleted')
  AND source_import.retention_due_at > clock_timestamp();
