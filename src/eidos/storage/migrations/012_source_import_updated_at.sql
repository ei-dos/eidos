ALTER TABLE source_imports
    ADD COLUMN updated_at timestamptz NOT NULL DEFAULT clock_timestamp();

CREATE FUNCTION eidos_touch_source_import_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END;
$$;

CREATE TRIGGER source_import_updated_at
    BEFORE UPDATE ON source_imports
    FOR EACH ROW EXECUTE FUNCTION eidos_touch_source_import_updated_at();
