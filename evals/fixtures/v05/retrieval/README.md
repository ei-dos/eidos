# v0.5 single-import retrieval conformance

Run from the repository root:

```sh
PYTHONPATH=src python3 scripts/v05/run_retrieval_conformance.py
PYTHONPATH=src python3 -m unittest tests.unit.test_v05_retrieval_conformance -v
```

The manifest binds the source message bundle, full case set, expected API oracle, run configuration, retrieval API source, runner code, and judgment protocol by SHA-256. The oracle is CTO-authored conformance data, not human gold. Reviewer-visible case and source identifiers are neutral sequence IDs rather than scenario names. `build_retrieval_review_packets()` builds independent A/B packets from only the query and source messages; it omits scenario labels, candidates, evidence-span labels, and oracle/API outputs. Packet bindings include a per-case source-message hash. A/B judgments and C adjudication use package-declared pseudonymous actor IDs; the validator requires three distinct IDs and validates answer hashes and evidence locators/spans against the exact blinded source packet. These IDs are not authenticated. This bundle contains no reviewer judgments or adjudications.

This suite invokes only `answer_synthetic_fixture` with one import per case. It does not exercise the multi-import API. Runtime inputs and expected outputs are separate files; expected outputs are never passed to the retriever. The eight English cases are evaluation-only conformance cases, not a statistical held-out sample. Time filtering reads `source_message_time`; an answered API response returns the existing `event_time` field.

Scenario limits:

- `negation_literal_query` retrieves an already structured negative claim only when the query also contains the negative wording. It does not establish general polarity understanding; a positive-polarity query over negative-only evidence is not covered.
- `quote_only_context_excluded` checks that retrieval ignores evidence already marked `context_only`. It does not test quote attribution classification.
- `explicit_adoption_prevalidated_span` checks retrieval from an already validated user-authored adoption span. It does not test whether an extractor can detect adoption.
- `ambiguous_multi_match_conflicts` checks that two different matching claims abstain with the existing `conflicting_evidence` reason. The API has no distinct semantic-ambiguity reason and this does not establish natural-language ambiguity detection.
- The suite makes no Korean retrieval, population, independent-human-gold, statistical-quality, or user-facing-quality claim.
