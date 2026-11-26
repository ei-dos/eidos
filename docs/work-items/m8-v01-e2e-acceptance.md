# M8 v0.1 end-to-end synthetic acceptance

## Scope

This is the M8 acceptance slice for the local v0.1 synthetic demo. It does not authorize a participant pilot, personal export processing, hosted AI transfer, or production deployment.

## Acceptance evidence

The focused integration test loads the checked-in M4 source and ULM fixtures, runs the M4 observation and Moonphase projection, verifies exact user evidence and unknown event time, and calls the M6 grounded-answer application for supported, unsupported, and unknown-time questions. It clears the synthetic repository state, confirms the prior answer is no longer available, and reruns the fixture to confirm deterministic output.

The answer repository adapter in the integration test is test-only and is built from the verified M4 synthetic result. M6's tenant-scoped PostgreSQL query and M7's local database reset are covered by separate focused PostgreSQL tests and the v0.1 demo operations runbook.

## Limits

This acceptance proves the synthetic module journey and its answer contract. It does not prove a browser-to-PostgreSQL deployed path, a production HTTP service, user usability, population representativeness, external provider deletion, or backup restoration. Keep those release gates separate.
