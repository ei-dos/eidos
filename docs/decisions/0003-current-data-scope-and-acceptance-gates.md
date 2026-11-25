# Decision 0003: Current data scope and approved acceptance gates

**Status:** Current owner-approved defaults, recorded 2026-11-24  
**Supersedes:** Conflicting earlier local planning notes and gate sizes where they differ from this record. Notion ADRs remain the source of product policy.

## OpenAI export boundary

For a user-provided OpenAI export, EIDOS may validate structure and timestamp field presence, format, timezone, and precision only. Do not inspect, analyze, upload, or persist conversation text. The existing full-content ChatGPT adapter is synthetic-fixture-only; a metadata-only audit implementation and verified field evidence are still required.

## Universal Model v1

- Include WordNet 3.0, ConceptNet 5.7.0, and SUMO snapshot `28851d64f51ed74339aa9d1397bab7dc0117bfa5` in separate provenance graphs.
- Preserve source predicates, release identity, checksum, license, and attribution. Complete applicable WordNet attribution, ConceptNet CC BY-SA, and SUMO GPL/credit obligations for distributions.
- Do not expose raw dataset dumps or substantial source extracts through product APIs.
- OMW remains optional and requires resource-specific license and Korean-coverage evidence. Korean mapping coverage and distribution-license evidence remain implementation gates.

## Statistical baseline

- Use `allenai/WildChat-4.8M`, ODC-BY 1.0, for user-role utterance aggregates only. The pinned repository revision and shard SHA-256 metadata are recorded in [the source manifest](../reference-data/wildchat-4.8m-source-manifest.json). Its manifest can be checked without downloading payloads using `python3 scripts/verify_wildchat_source_manifest.py`.
- Record exact Korean conversation counts and cohort stability from the pinned revision. Do not infer an exact count from a viewer's partial lower bound.
- Baseline outputs must not retain raw text, quotes, conversation/turn identifiers, IP values, geography, or request headers. Dimensions without sufficient Korean support or stability are exploratory.

## Mapping evaluation

Build 200 contextual Korean and 200 contextual English gold examples, with two independent annotators and adjudication. High-confidence automatic display requires held-out precision@1 with a 95% Wilson lower bound of at least 0.85. Until then, nearest mappings remain visible as low-confidence/broader where appropriate.

## Operations targets and budget

Approved targets, not measured results:

- Calendar-month availability ≥99.0%; valid authenticated API 5xx ≤1%.
- Read/search P95 ≤2 seconds; evidence-grounded answer P95 ≤60 seconds.
- Import P95 ≤30 minutes for up to 10k messages and ≤2 hours for up to 100k; 99% of valid imports up to 100k reach terminal or user-visible partial success within 6 hours.
- Deletion read/new-job/provider-dispatch block P99 ≤1 second.
- Monthly operations hard cap USD 1,000; warn at USD 700; at cap stop new imports and nonessential analysis while authentication, deletion, and security remain active.

All targets remain unmeasured until representative load/failure tests and operating-cost evidence exist.

## Backup and pilot gates

- Provider selection is closed by owner confirmation. Record the actual provider/service/resource configuration and purge API/contract scope, then retain end-to-end purge and restore-rehearsal evidence. No personal data processing before that evidence is accepted.
- Immutable/PITR backup and crypto-erasure are prohibited. Do not mark deletion complete before every storage, search, dispatch, replica, backup, and restore path has proof.
- Closed pilot: eight participants maximum, in two cohorts of four. Require zero critical privacy/security incidents, 100% claim evidence traceability, deletion proof for all eight, and at least 7/8 independently completing the core journey and explaining evidence/uncertainty. This supports usability only, not population representation.

This decision records policy and gates. It does not assert implementation, source processing, benchmark results, measured SLO attainment, or M7 completion.
