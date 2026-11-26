# M4 synthetic journey

## Goal and boundary

Implement one provider-free synthetic journey from an authored input to an evidence-linked PDM observation, a version-pinned synthetic ULM mapping, and a Moonphase read model. The ULM fixture contains only a few concepts and is read-only. No personal records are used.

Explicit exclusions: large ontology ingestion, licensing or coverage study, WildChat or statistical baseline, Differential Model, RDF or triplestore, Graph RAG, salience research, broad taxonomy evaluation, user correction, and version migration.

## Data contracts

- The source fixture is marked `synthetic_only`; its source role must be `user`.
- A versioned deterministic rule derives one claim from the exact synthetic utterance. Evidence offsets use Unicode code points into that source text, and the emitted quote is sliced from it.
- PDM keeps event time explicitly `unknown`, observation confidence unset, and evidence confidence separate.
- ULM concepts live in `evals/fixtures/ulm-synthetic-v1.json`, keyed by the immutable fixture version. A deterministic exact alias maps to one concept or yields an explicit `unmapped` record.
- Moonphase is a read-only join by observation ID. ULM records contain no user ownership fields.

## Acceptance evidence

`tests/unit/test_m4_synthetic_path.py` covers exact evidence, user role, unknown event time, separated confidence fields, versioned deterministic mapping, explicit unmapped status, and refusal of non-synthetic or invalid evidence input.

## Privacy and security

Fixtures are synthetic and contain no personal records. The M4 builder is intentionally separate from imported-export attribution validation and does not relax M3 fail-closed behavior.
