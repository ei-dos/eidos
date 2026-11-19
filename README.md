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

## Initial stage

This repository is a structured starting point. Agree on a representative synthetic import fixture and versioned canonical contract before independent implementation. Do not connect production personal data or external model providers until consent, retention, and transfer boundaries are agreed.

The first approved vertical slice is implemented as a deterministic synthetic fixture pipeline. It demonstrates role-preserving parsing, candidate generation, evidence validation, append-only review records, and an in-memory replay guard. The replay guard is evaluation-only; this is not yet a persistent API or worker deployment.

## Run the synthetic slice

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python scripts/run_synthetic_fixture.py
python -m unittest discover -s tests -v
```

The fixture contains fabricated text and placeholder digests only. IDs and digest generation remain implementation-specific open decisions; the fixture adapter receives its example values rather than defining production policies.

## Notion references

- [EIDOS Project](https://app.notion.com/p/41d3269b1acd81bd9e66db16b3011fbd)
- [Multi-Agent Development](https://app.notion.com/p/41d3269b1acd8130afdbd554d75c1049)
- [Team Model](https://app.notion.com/p/41d3269b1acd8170b18dc943158a2468)
- [System Architecture](https://app.notion.com/p/41d3269b1acd818da801f1ba3bb4766e)
- [Canonical Data Contracts](https://app.notion.com/p/41d3269b1acd8178b756ce98d0e27c30)
- [Data Storage Design](https://app.notion.com/p/41d3269b1acd8127ace1d5dcd7d0714b)
