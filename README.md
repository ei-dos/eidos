# EIDOS

EIDOS organizes traces from a person's records so they can explore their own shape and change. It presents evidence, time context, and uncertainty; it does not define who someone is or decide who they should become.

## Principles

- Use a shared 12-dimension coordinate system without requiring every dimension or collapsing everything into one score.
- Preserve source, evidence, time, and lineage for every derived observation.
- Store machine-generated candidates separately from user-authored interpretation.
- Treat correction, export, and deletion as part of the data lifecycle.
- Begin with a PostgreSQL-centered modular monolith. Add infrastructure only when measured needs justify it.
- Keep raw personal records out of logs, fixtures, and version control.

## Repository map

```text
contracts/       Versioned canonical schemas shared across workstreams
docs/            Architecture, decisions, and task briefs
src/eidos/       Modules with explicit ownership boundaries
tests/           Unit, contract, and integration checks
evals/           Synthetic fixtures and versioned golden evaluation cases
scripts/         Local developer and data-quality utilities
```

See [parallel-work guide](docs/parallel-work.md) before splitting implementation across agents and [architecture](docs/architecture/system.md) for initial boundaries.

## Current stage

Canonical contract v1 and dimension registry v1 are approved. The runnable synthetic pipeline uses the canonical v1 contract, and PostgreSQL storage has migrations and tenant-scoped repository operations. Import idempotency and retention metadata are governed by [Decision 0002](docs/decisions/0002-import-intent-retention.md); current data boundaries and acceptance gates are in [Decision 0003](docs/decisions/0003-current-data-scope-and-acceptance-gates.md). User-provided OpenAI exports are limited to a not-yet-implemented metadata-only audit; the legacy full-content adapter is for synthetic fixtures only. No production personal data, external model provider, authenticated API, deployed job queue, or purge worker is enabled.

## Run the v1 synthetic demonstration

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python scripts/run_synthetic_fixture.py
python -m unittest discover -s tests -v
```

The demo reads exact source bytes and prints records that match the v1 golden fixture. It uses synthetic data only, with computed source/message digests, fixed UUIDv7 example IDs, separate dimension candidates, explicit fixture consent metadata, typed event time, and replay checks. PostgreSQL repositories support request-key idempotency, per-import one-year retention metadata, and forced tenant RLS. Production authentication, retention execution, deletion/purge propagation, worker orchestration, and deletion evidence remain unimplemented.

## Notion references

- [EIDOS Project](https://app.notion.com/p/41d3269b1acd81bd9e66db16b3011fbd)
- [Multi-Agent Development](https://app.notion.com/p/41d3269b1acd8130afdbd554d75c1049)
- [Team Model](https://app.notion.com/p/41d3269b1acd8170b18dc943158a2468)
- [System Architecture](https://app.notion.com/p/41d3269b1acd818da801f1ba3bb4766e)
- [Canonical Data Contracts](https://app.notion.com/p/41d3269b1acd8178b756ce98d0e27c30)
- [Data Storage Design](https://app.notion.com/p/41d3269b1acd8127ace1d5dcd7d0714b)
