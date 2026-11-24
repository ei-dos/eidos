-- Permit only the storage-owned successful completion transition after a
-- leased extraction and its outputs have been committed in the same transaction.
-- Deletion transitions and all other import updates retain migration 004 rules.
CREATE OR REPLACE FUNCTION restrict_source_import_updates()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF current_user = 'eidos_maintenance' THEN
        RETURN NEW;
    END IF;

    IF current_setting('eidos.operation', true) = 'import_completion'
       AND OLD.status = 'processing'
       AND NEW.status = 'completed'
       AND (to_jsonb(NEW) - ARRAY['status', 'accepted_at', 'retention_due_at'])
           IS NOT DISTINCT FROM
           (to_jsonb(OLD) - ARRAY['status', 'accepted_at', 'retention_due_at']) THEN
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
