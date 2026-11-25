ALTER TABLE evidence_spans
    ADD COLUMN attribution_status text NOT NULL DEFAULT 'uncertain',
    ADD COLUMN attribution_reason text NOT NULL DEFAULT 'PREEXISTING_UNCLASSIFIED',
    ADD COLUMN label_verification text NOT NULL DEFAULT 'unverified',
    ADD CONSTRAINT evidence_attribution_status_allowlist
        CHECK (attribution_status IN ('direct_evidence', 'context_only', 'uncertain')),
    ADD CONSTRAINT evidence_attribution_reason_allowlist
        CHECK (attribution_reason IN (
            'PREEXISTING_UNCLASSIFIED',
            'MISSING_OR_INVALID_ATTRIBUTION',
            'THIRD_PARTY_QUOTE',
            'AMBIGUOUS_QUOTE_ADOPTION',
            'AMBIGUOUS_ADOPTION',
            'INVALID_ADOPTION',
            'INVALID_ADOPTION_SCOPE',
            'INVALID_ATTRIBUTION_OFFSETS',
            'UNVERIFIED_ATTRIBUTION_LABELS',
            'NON_USER_ROLE',
            'USER_AUTHORED_SPAN'
        )),
    ADD CONSTRAINT evidence_label_verification_allowlist
        CHECK (label_verification IN ('unverified', 'verified')),
    ADD CONSTRAINT evidence_attribution_state_consistency
        CHECK (
            (
                attribution_status = 'direct_evidence'
                AND attribution_reason = 'USER_AUTHORED_SPAN'
                AND label_verification = 'verified'
                AND validation_status = 'valid'
            )
            OR (
                attribution_status = 'context_only'
                AND attribution_reason IN ('THIRD_PARTY_QUOTE', 'NON_USER_ROLE')
            )
            OR (
                attribution_status = 'uncertain'
                AND attribution_reason NOT IN (
                    'USER_AUTHORED_SPAN', 'THIRD_PARTY_QUOTE', 'NON_USER_ROLE'
                )
            )
        ),
    ADD CONSTRAINT evidence_direct_attribution_disabled_until_trusted_source
        CHECK (attribution_status <> 'direct_evidence');
