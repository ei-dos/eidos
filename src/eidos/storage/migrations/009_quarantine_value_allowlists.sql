-- Keep persisted quarantine metadata categorical even for direct SQL callers.
ALTER TABLE import_quarantine_records
    ADD CONSTRAINT import_quarantine_role_allowlist
        CHECK (original_role IN ('system', 'developer', 'user', 'assistant', 'tool', 'unknown')),
    ADD CONSTRAINT import_quarantine_type_allowlist
        CHECK (unsupported_type IN ('text', 'image', 'audio', 'video', 'file', 'refusal', 'tool_call', 'other'));
