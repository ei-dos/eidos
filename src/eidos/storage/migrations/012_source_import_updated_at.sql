ALTER TABLE source_imports
    ADD COLUMN updated_at timestamptz;

DO $$
DECLARE
    tenant_id text;
BEGIN
    -- FORCE RLS tables are visible to the migration owner only with a tenant context.
    FOR tenant_id IN SELECT DISTINCT user_id FROM source_imports LOOP
        PERFORM set_config('eidos.tenant_id', tenant_id, true);
        UPDATE source_imports AS i
        SET updated_at = GREATEST(
            i.accepted_at,
            COALESCE((SELECT max(j.updated_at) FROM conversation_jobs j
                      WHERE j.user_id = i.user_id AND j.source_import_id = i.source_import_id), i.accepted_at),
            COALESCE((SELECT max(o.updated_at) FROM import_job_outcomes o
                      WHERE o.user_id = i.user_id AND o.source_import_id = i.source_import_id), i.accepted_at),
            COALESCE((SELECT max(d.requested_at) FROM source_import_deletion_requests d
                      WHERE d.user_id = i.user_id AND d.source_import_id = i.source_import_id), i.accepted_at),
            COALESCE((SELECT max(s.updated_at) FROM import_deletion_steps s
                      WHERE s.user_id = i.user_id AND s.source_import_id = i.source_import_id), i.accepted_at)
        )
        WHERE i.user_id = tenant_id;
    END LOOP;
END;
$$;

ALTER TABLE source_imports
    ALTER COLUMN updated_at SET DEFAULT clock_timestamp(),
    ALTER COLUMN updated_at SET NOT NULL;

CREATE FUNCTION eidos_touch_source_import_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END;
$$;

CREATE TRIGGER source_import_updated_at
    BEFORE UPDATE ON source_imports
    FOR EACH ROW EXECUTE FUNCTION eidos_touch_source_import_updated_at();
