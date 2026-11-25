CREATE TABLE extraction_run_leases (
    user_id text NOT NULL,
    extraction_run_id uuid NOT NULL,
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_owner text,
    lease_token uuid,
    lease_expires_at timestamptz,
    PRIMARY KEY (user_id, extraction_run_id),
    FOREIGN KEY (user_id, extraction_run_id)
        REFERENCES extraction_runs (user_id, extraction_run_id) ON DELETE CASCADE,
    CHECK (
        (lease_owner IS NULL AND lease_token IS NULL AND lease_expires_at IS NULL)
        OR
        (lease_owner IS NOT NULL AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)
    )
);

INSERT INTO extraction_run_leases (user_id, extraction_run_id)
SELECT user_id, extraction_run_id FROM extraction_runs;

CREATE INDEX extraction_run_leases_available
    ON extraction_run_leases (user_id, available_at, extraction_run_id);
