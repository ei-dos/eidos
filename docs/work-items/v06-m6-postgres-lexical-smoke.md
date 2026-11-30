# v0.6 PostgreSQL lexical smoke

## Scope

This code path is a local software-correctness slice for the v0.6 M6 dependency.
It uses only `evals/fixtures/m4-synthetic-journey-v1.json`. The smoke query and
control are not an evaluation set, judgment source, or quality measurement.

`CanonicalStorage.lookup_v06_synthetic_index_lexical` runs PostgreSQL's
`simple` `plainto_tsquery` against the exact supplied `CorpusRecord` source span,
joined to its active tenant-scoped synthetic index entry and source hashes. The
source text is sent as a statement value for that transaction and is not
persisted by this query path. It returns all matches without ranking. The
adapter verifies source bytes and emits content-free source locators, offsets,
and hashes as `candidate_evidence`; it does not produce a semantic answer.

Supported filters are exact source-record ID, message ID, and source-time value.
Unknown-time requests, unsupported queries, and unsupported filters abstain.
Each search is restricted to exactly one source record; mixed-source inputs
abstain before database access. Dimension and event-time filtering are not
implemented; unknown source time is never replaced with another clock.

## Identity and limits

The response pins query-reference ID and query digest, index identity and
manifest, corpus manifest, and the versioned PostgreSQL query configuration.
The query configuration uses PostgreSQL's `simple` parser for this English
synthetic smoke only. It makes no Korean or language-quality claim.

The PostgreSQL full-text vector is computed from supplied source-span text for
each call; no persistent full-text column or schema migration is introduced.
This is not M6 acceptance, an evaluated baseline, a performance result, or
authorization for production retrieval. Frozen v0.5 judgments are not consumed.
