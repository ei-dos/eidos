# M8 v0.1 end-to-end synthetic acceptance

**Status:** Local screen path implemented; M8 acceptance remains in progress pending an integrated browser walkthrough and PM acceptance.

## Scope

This is the M8 acceptance slice for the local v0.1 synthetic demo. It does not authorize a participant pilot, personal export processing, hosted AI transfer, or production deployment. The M8 screen uses only the checked-in M4 synthetic source and ULM registry, persisted as a local JSON demo state; the M6 answer application reads that same state through a synthetic repository adapter.

## Acceptance evidence

The loopback HTTP acceptance test exercises the same-origin M5 page and API: initialize the persisted M4 journey; retrieve exact user-authored evidence, mapped concept, and unknown event time; request a supported grounded answer; verify unsupported and unknown-time abstentions; reset and reinitialize; restart the server against the same state path and replay the grounded answer. A focused backend check confirms the M5 page and script are served from the allowlisted local routes. The M5 screen renders the persisted observation and Moonphase evidence, submits M6 questions, and displays answer/abstention plus exact evidence offsets and time.

Commands from the repository root:

    PYTHONPATH=src python3 -m eidos.demo.local_backend

Open `http://127.0.0.1:8765/`. To keep state isolated, set `EIDOS_M8_DEMO_STATE_PATH` to a local temporary JSON path. The screen's reset removes that synthetic state; reinitialize restores the checked-in fixture journey. See [the local API runbook](../runbooks/m8-local-demo-api.md).

## Limits and remaining acceptance

The HTTP and static-asset paths have focused automated evidence. A browser-host walkthrough was unavailable in the current execution environment, so visible interaction has not yet been manually observed; PM acceptance is also pending. The M6 retrieval implementation is deterministic lexical retrieval over this one English synthetic fixture, not semantic search or a claim about Korean query coverage.

This acceptance does not prove a browser-to-PostgreSQL deployed path, production authentication, user usability, population representativeness, external provider deletion, backup restoration, or production readiness. The separate production M7 evidence gates remain open. Local v0.1 M8 does not process personal data and is not gated on production M7 or the participant pilot.
