CREATE TABLE source_imports (
    user_id text NOT NULL,
    source_import_id uuid NOT NULL,
    source_type text NOT NULL,
    source_content_hash text NOT NULL,
    consent_record_id uuid NOT NULL,
    consent_version text NOT NULL,
    consent_scope_ids jsonb NOT NULL CHECK (jsonb_typeof(consent_scope_ids) = 'array'),
    consent_status text NOT NULL CHECK (consent_status IN ('pending', 'verified', 'revoked', 'expired')),
    status text NOT NULL CHECK (status IN ('created', 'validating', 'processing', 'completed', 'completed_with_errors', 'failed', 'cancelled', 'deletion_pending', 'deleted')),
    observed_at text NOT NULL,
    recorded_at text NOT NULL,
    source_locator text NOT NULL,
    parser_name text NOT NULL,
    parser_version text NOT NULL,
    failure_code text,
    failure_code_present boolean NOT NULL DEFAULT true,
    schema_version text NOT NULL CHECK (schema_version = '1'),
    PRIMARY KEY (user_id, source_import_id),
    CHECK (substring(source_import_id::text FROM 15 FOR 1) = '7'),
    CHECK (source_content_hash ~ '^sha256:raw-v1:[0-9a-f]{64}$'),
    CHECK (failure_code IS NULL OR failure_code ~ '^[A-Z][A-Z0-9_]*$'),
    CHECK (status NOT IN ('processing', 'completed', 'completed_with_errors') OR consent_status = 'verified')
);

CREATE TABLE messages (
    user_id text NOT NULL,
    message_id uuid NOT NULL,
    source_import_id uuid NOT NULL,
    conversation_id text NOT NULL,
    source_message_id text,
    source_record_index integer NOT NULL CHECK (source_record_index >= 0),
    locator_parser_version text NOT NULL,
    role text NOT NULL CHECK (role IN ('user', 'assistant', 'tool', 'system', 'developer', 'unknown')),
    original_role text,
    sequence integer NOT NULL CHECK (sequence >= 0),
    event_time jsonb,
    observed_at text NOT NULL,
    recorded_at text NOT NULL,
    parser_version text NOT NULL,
    content_digest text NOT NULL,
    provenance jsonb NOT NULL CHECK (jsonb_typeof(provenance) = 'object'),
    schema_version text NOT NULL CHECK (schema_version = '1'),
    PRIMARY KEY (user_id, message_id),
    UNIQUE (user_id, message_id, source_import_id),
    UNIQUE (user_id, source_import_id, sequence),
    UNIQUE (user_id, source_import_id, conversation_id, source_record_index, locator_parser_version),
    FOREIGN KEY (user_id, source_import_id) REFERENCES source_imports (user_id, source_import_id),
    CHECK (substring(message_id::text FROM 15 FOR 1) = '7'),
    CHECK (content_digest ~ '^sha256:jcs-rfc8785-message-v1:[0-9a-f]{64}$'),
    CHECK (event_time IS NULL OR jsonb_typeof(event_time) = 'object')
);

CREATE UNIQUE INDEX messages_source_id_per_import
    ON messages (user_id, source_import_id, source_message_id)
    WHERE source_message_id IS NOT NULL;

CREATE INDEX messages_import_sequence
    ON messages (user_id, source_import_id, sequence);

CREATE TABLE message_content_parts (
    user_id text NOT NULL,
    message_id uuid NOT NULL,
    content_part_id uuid NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    part_type text NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    PRIMARY KEY (user_id, message_id, content_part_id),
    UNIQUE (user_id, message_id, ordinal),
    FOREIGN KEY (user_id, message_id) REFERENCES messages (user_id, message_id),
    CHECK (substring(content_part_id::text FROM 15 FOR 1) = '7'),
    CHECK (payload ->> 'content_part_id' = content_part_id::text),
    CHECK (payload ->> 'type' = part_type)
);

CREATE TABLE extraction_runs (
    user_id text NOT NULL,
    extraction_run_id uuid NOT NULL,
    source_import_id uuid NOT NULL,
    idempotency_key jsonb NOT NULL CHECK (jsonb_typeof(idempotency_key) = 'object'),
    extractor_name text NOT NULL,
    extractor_version text NOT NULL,
    prompt_version text,
    provider text,
    model text,
    schema_version text NOT NULL CHECK (schema_version = '1'),
    started_at text,
    finished_at text,
    status text NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'retryable_failed', 'terminal_failed', 'cancelled')),
    attempt integer NOT NULL CHECK (attempt >= 1),
    failure_code text,
    metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),
    PRIMARY KEY (user_id, extraction_run_id),
    UNIQUE (user_id, extraction_run_id, source_import_id),
    UNIQUE (user_id, idempotency_key),
    FOREIGN KEY (user_id, source_import_id) REFERENCES source_imports (user_id, source_import_id),
    CHECK (substring(extraction_run_id::text FROM 15 FOR 1) = '7'),
    CHECK (idempotency_key ->> 'source_import_id' = source_import_id::text),
    CHECK (idempotency_key ->> 'operation' = 'observation_extraction'),
    CHECK (jsonb_typeof(idempotency_key -> 'input_message_ids') = 'array'),
    CHECK (idempotency_key ->> 'schema_version' = schema_version),
    CHECK (failure_code IS NULL OR failure_code ~ '^[A-Z][A-Z0-9_]*$')
);

CREATE TABLE extraction_run_inputs (
    user_id text NOT NULL,
    extraction_run_id uuid NOT NULL,
    source_import_id uuid NOT NULL,
    message_id uuid NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    PRIMARY KEY (user_id, extraction_run_id, ordinal),
    UNIQUE (user_id, extraction_run_id, message_id),
    FOREIGN KEY (user_id, extraction_run_id, source_import_id)
        REFERENCES extraction_runs (user_id, extraction_run_id, source_import_id),
    FOREIGN KEY (user_id, message_id, source_import_id)
        REFERENCES messages (user_id, message_id, source_import_id)
);

CREATE TABLE observation_candidates (
    user_id text NOT NULL,
    observation_candidate_id uuid NOT NULL,
    source_import_id uuid NOT NULL,
    extraction_run_id uuid NOT NULL,
    dimension_id text,
    dimension_registry_version text,
    claim text NOT NULL,
    epistemic_type text NOT NULL CHECK (epistemic_type IN ('fact', 'observation', 'inference', 'prediction')),
    confidence double precision CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
    event_time jsonb,
    candidate_status text NOT NULL CHECK (candidate_status IN ('candidate', 'evidence_validated', 'quarantined', 'invalidated', 'superseded')),
    created_at text NOT NULL,
    schema_version text NOT NULL CHECK (schema_version = '1'),
    PRIMARY KEY (user_id, observation_candidate_id),
    UNIQUE (user_id, observation_candidate_id, source_import_id),
    FOREIGN KEY (user_id, source_import_id) REFERENCES source_imports (user_id, source_import_id),
    FOREIGN KEY (user_id, extraction_run_id, source_import_id)
        REFERENCES extraction_runs (user_id, extraction_run_id, source_import_id),
    CHECK (substring(observation_candidate_id::text FROM 15 FOR 1) = '7'),
    CHECK (event_time IS NULL OR jsonb_typeof(event_time) = 'object'),
    CHECK (dimension_id IS NULL OR dimension_id IN (
        'interest_topics', 'inquiry_depth', 'preferences', 'aesthetics_expression',
        'core_values', 'decision_criteria', 'goals_aspirations', 'motivation_drivers',
        'thinking_style', 'emotional_responses', 'behavior_patterns', 'relationship_style'
    )),
    CHECK ((dimension_id IS NULL AND dimension_registry_version IS NULL)
        OR (dimension_id IS NOT NULL AND dimension_registry_version = '1'))
);

CREATE TABLE evidence_spans (
    user_id text NOT NULL,
    evidence_span_id uuid NOT NULL,
    source_import_id uuid NOT NULL,
    observation_candidate_id uuid NOT NULL,
    message_id uuid NOT NULL,
    content_part_id uuid NOT NULL,
    start_offset integer NOT NULL CHECK (start_offset >= 0),
    end_offset integer NOT NULL CHECK (end_offset > start_offset),
    offset_unit text NOT NULL CHECK (offset_unit = 'unicode_code_point'),
    quote_digest text,
    validation_status text NOT NULL CHECK (validation_status IN ('pending', 'valid', 'invalid')),
    schema_version text NOT NULL CHECK (schema_version = '1'),
    PRIMARY KEY (user_id, evidence_span_id),
    FOREIGN KEY (user_id, observation_candidate_id, source_import_id)
        REFERENCES observation_candidates (user_id, observation_candidate_id, source_import_id),
    FOREIGN KEY (user_id, message_id, source_import_id)
        REFERENCES messages (user_id, message_id, source_import_id),
    FOREIGN KEY (user_id, message_id, content_part_id)
        REFERENCES message_content_parts (user_id, message_id, content_part_id),
    CHECK (substring(evidence_span_id::text FROM 15 FOR 1) = '7'),
    CHECK (quote_digest IS NULL OR quote_digest ~ '^sha256:utf8-span-v1:[0-9a-f]{64}$')
);

CREATE TABLE user_annotations (
    user_id text NOT NULL,
    user_annotation_id uuid NOT NULL,
    observation_candidate_id uuid NOT NULL,
    revision integer NOT NULL CHECK (revision >= 1),
    action text NOT NULL CHECK (action IN ('accept', 'edit', 'hold', 'reject')),
    edited_claim text,
    interpretation text,
    recorded_at text NOT NULL,
    supersedes_annotation_id text,
    schema_version text NOT NULL CHECK (schema_version = '1'),
    PRIMARY KEY (user_id, user_annotation_id),
    UNIQUE (user_id, observation_candidate_id, revision),
    FOREIGN KEY (user_id, observation_candidate_id)
        REFERENCES observation_candidates (user_id, observation_candidate_id),
    CHECK (substring(user_annotation_id::text FROM 15 FOR 1) = '7'),
    CHECK (action <> 'edit' OR (edited_claim IS NOT NULL AND length(edited_claim) > 0))
);

CREATE TABLE user_annotation_evidence_spans (
    user_id text NOT NULL,
    user_annotation_id uuid NOT NULL,
    evidence_span_id uuid NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    PRIMARY KEY (user_id, user_annotation_id, evidence_span_id),
    UNIQUE (user_id, user_annotation_id, ordinal),
    FOREIGN KEY (user_id, user_annotation_id)
        REFERENCES user_annotations (user_id, user_annotation_id),
    FOREIGN KEY (user_id, evidence_span_id)
        REFERENCES evidence_spans (user_id, evidence_span_id)
);

CREATE INDEX observation_candidates_by_run
    ON observation_candidates (user_id, extraction_run_id);

CREATE INDEX evidence_spans_by_candidate
    ON evidence_spans (user_id, observation_candidate_id);

CREATE INDEX user_annotations_by_candidate
    ON user_annotations (user_id, observation_candidate_id, revision DESC);
