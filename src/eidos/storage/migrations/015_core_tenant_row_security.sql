-- Apply tenant row-level security to the canonical lifecycle tables.
DO $$
DECLARE
    table_name text;
    row_scope text;
    active_scope text;
    row_check text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'source_imports',
        'source_import_intents',
        'source_import_deletion_requests',
        'messages',
        'message_content_parts',
        'extraction_runs',
        'extraction_run_inputs',
        'extraction_run_leases',
        'observation_candidates',
        'evidence_spans',
        'user_annotations',
        'user_annotation_evidence_spans',
        'tenant_lifecycle_controls',
        'tenant_deletion_store_proofs'
    ] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format('DROP POLICY IF EXISTS eidos_tenant_isolation ON %I', table_name);
        IF table_name = 'source_imports' THEN
            EXECUTE 'DROP POLICY IF EXISTS eidos_tenant_update ON source_imports';
            EXECUTE 'DROP POLICY IF EXISTS eidos_tenant_insert ON source_imports';
        END IF;
        active_scope := CASE table_name
            WHEN 'source_imports' THEN
                'status NOT IN (''deletion_pending'',''deleted'') AND retention_due_at > clock_timestamp()'
            WHEN 'messages' THEN
                'EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id=messages.user_id AND i.source_import_id=messages.source_import_id)'
            WHEN 'message_content_parts' THEN
                'EXISTS (SELECT 1 FROM messages m WHERE m.user_id=message_content_parts.user_id AND m.message_id=message_content_parts.message_id)'
            WHEN 'extraction_runs' THEN
                'EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id=extraction_runs.user_id AND i.source_import_id=extraction_runs.source_import_id)'
            WHEN 'extraction_run_inputs' THEN
                'EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id=extraction_run_inputs.user_id AND i.source_import_id=extraction_run_inputs.source_import_id)'
            WHEN 'extraction_run_leases' THEN
                'EXISTS (SELECT 1 FROM extraction_runs r WHERE r.user_id=extraction_run_leases.user_id AND r.extraction_run_id=extraction_run_leases.extraction_run_id)'
            WHEN 'observation_candidates' THEN
                'EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id=observation_candidates.user_id AND i.source_import_id=observation_candidates.source_import_id)'
            WHEN 'evidence_spans' THEN
                'EXISTS (SELECT 1 FROM source_imports i WHERE i.user_id=evidence_spans.user_id AND i.source_import_id=evidence_spans.source_import_id)'
            WHEN 'user_annotations' THEN
                'EXISTS (SELECT 1 FROM observation_candidates c WHERE c.user_id=user_annotations.user_id AND c.observation_candidate_id=user_annotations.observation_candidate_id)'
            WHEN 'user_annotation_evidence_spans' THEN
                'EXISTS (SELECT 1 FROM user_annotations a WHERE a.user_id=user_annotation_evidence_spans.user_id AND a.user_annotation_id=user_annotation_evidence_spans.user_annotation_id)'
            ELSE 'true'
        END;
        row_scope := 'user_id = current_setting(''eidos.tenant_id'', true)';
        IF table_name NOT IN ('tenant_lifecycle_controls','tenant_deletion_store_proofs',
                              'source_import_intents','source_import_deletion_requests') THEN
            row_scope := row_scope || format(
                ' AND (current_setting(''eidos.operation'',true) = ''lifecycle'' OR (%s AND EXISTS (SELECT 1 FROM tenant_lifecycle_controls t WHERE t.user_id=%I.user_id AND NOT t.data_disabled)))',
                active_scope, table_name);
        END IF;
        -- Source status transitions are validated by lifecycle/tenant triggers.
        row_check := CASE WHEN table_name='source_imports'
            THEN 'user_id = current_setting(''eidos.tenant_id'', true)' ELSE row_scope END;
        EXECUTE format('CREATE POLICY eidos_tenant_isolation ON %I USING (%s) WITH CHECK (%s)',
                       table_name, row_scope, row_check);
    END LOOP;
END
$$;
