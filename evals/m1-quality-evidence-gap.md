# M1 quality evidence gap

## Existing synthetic slice evidence

The canonical v1 synthetic fixture already has focused acceptance coverage:

- `tests/quality/test_harness.py` checks canonical schema and golden-record equality, exact evidence positions, user-only evidence attribution, deterministic replay and changed-input rejection, safe failure behavior, and source-text log redaction.
- `tests/unit/test_canonical_v1_pipeline.py` checks golden output, replay behavior, and rejection of revoked consent before import.
- `tests/quality/test_chatgpt_export_eval.py` checks the synthetic-only ChatGPT JSON/ZIP adapter path, invalid archive failure, and that full-content parser entry points are disabled unless explicitly given synthetic-fixture mode.

This is evidence for fabricated fixtures only. Existing assertions are inspected here, not rerun for this note. The synthetic pipeline has no production store, worker, authenticated API, or actual user export path; its harness already reports retry and ownership checks as not covered.

## M1 persistence proof

The M1 driver is `scripts/run_synthetic_postgres_slice.py`. It stores the fixture import and messages, claims an extraction run, atomically persists candidates/evidence/annotations with successful run completion, and builds the draft projection from persisted records. It was run twice against a temporary local PostgreSQL database after migrations 001–004; both runs matched the approved synthetic golden records. The temporary database was discarded. The focused storage integration case for stale-lease rollback and successful atomic completion passed. No persistent `DATABASE_URL` is configured in the workspace.

The remaining M1 gate is Engineering Lead review and Product Owner approval; this evidence does not authorize real user data processing or mark M1 complete.

The metadata-only audit for actual OpenAI exports is a separate follow-up. No actual export should be opened, and inferred fields in synthetic fixtures do not establish the actual format contract.
