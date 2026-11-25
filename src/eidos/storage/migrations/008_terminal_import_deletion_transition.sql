-- Terminal processing outcomes remain deletable through the established lifecycle.
CREATE OR REPLACE FUNCTION eidos_guard_import_terminal_status() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status IN ('completed', 'completed_with_errors', 'failed', 'cancelled')
       AND NEW.status IS DISTINCT FROM OLD.status
       AND NEW.status NOT IN ('deletion_pending', 'deleted') THEN
        RAISE EXCEPTION 'IMPORT_STATUS_TERMINAL' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status IN ('completed', 'completed_with_errors')
       AND OLD.status <> 'processing' THEN
        RAISE EXCEPTION 'IMPORT_NOT_PROCESSING' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
