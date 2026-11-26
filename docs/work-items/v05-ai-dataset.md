# v0.5 AI dataset preparation and evaluation

## Goal and boundaries

Build a reproducible, evidence-preserving evaluation-data path and annotation workflow from project-owned synthetic fixtures. Do not read or ingest actual personal exports, download/process external corpus candidates, send source text to hosted AI, or claim population/service representativeness. A licensed source is blocked before extraction until its exact release, checksum, attribution, permitted purpose, and retention are approved in its manifest. Synthetic work may proceed independently of those external rights gates.

## Frozen dependency order

1. M2 freezes label, evidence, annotator, and review-state semantics before M1 schemas or label-bearing data runs are frozen. M1 may build a source-only pipeline skeleton meanwhile.
2. M3/M7 release identity and rights lifecycle can proceed alongside source-only M1 work. Release outputs are immutable; a changed source, parser, transform, schema, guideline, split, or evaluator creates a new version.
3. M1 source normalization precedes M4 chunk/evidence transformation. Every derived chunk retains source release/record, conversation group, message/content-part locator, role, locale, source time or explicit unknown, and half-open Unicode-code-point offsets into exact unnormalized source text.
4. M5 review UI consumes the frozen M2 annotation contract and M1/M4 evidence locator. Two reviewers' records remain independent until adjudication; model output is never treated as a gold label.
5. M6 evaluates a versioned, group-split held-out set. Keep expected labels/evidence out of model input. Record example counts and independent source/conversation-group counts by language and mutually exclusive expression type. Only a language×type cell with a 95% Wilson precision lower bound >=0.85 may be described as high-confidence; sparse, dependent, unmeasured, or failing cells remain low-confidence/broader/exploratory. The target of 200 KO + 200 EN examples and two independent annotators plus adjudication is not evidence that the examples or reviewers already exist.
6. M8 connects only implemented M1–M7 behavior and evidence; it does not waive rights, human annotation, deletion, or evaluation gates.

M2 label semantics: each example represents one atomic expression; separable expressions use separate examples. The mutually exclusive starter labels are emotion, intent, preference, fact, other, and unknown. `fact` means self-reported content, not verified truth. Do not force a priority when types overlap. Positive labels require a validated exact span from a user-authored message. `unknown` means ambiguity or insufficient evidence after context review; it requires the source locator and an explicit reason, may omit a positive evidence span, and any cited ambiguous text remains context-only. Evaluate unknown/abstention separately from substantive expression-type precision cells.

Expression-type labels are stratification metadata, not mapping gold labels. Human `MappingJudgment` records are separate and independent, pinned to one `registry_version` and `guideline_version`; a positive judgment has one adjudicated `expected_concept_id` and a verified exact user-authored supporting span. If annotators cannot select one nearest common concept under that registry and guideline, record `unknown`/`ambiguous` with a non-empty, specific reason (reason vocabulary is open; the implementation enforces a maximum field length) and optional context-only span. M6 compares a positive adjudicated target to the machine's top-1 concept candidate per language×expression type, reporting 95% Wilson intervals; unknown/ambiguous gold is excluded from that precision denominator, while interpretation/display abstention and coverage are reported separately. Do not encode an absent prediction as the expected target: the system still persists its mandatory nearest candidate. Machine candidates never become human judgments.

The pinned v0.5 run configuration is `configs/v05/dataset-config-v1.json`. Release manifests must checksum these exact config bytes; a bare checksum string is not sufficient evidence of configuration identity.

## Workstream ownership

| Owner | Milestones and exclusive paths | Dependencies | Completion evidence |
| --- | --- | --- | --- |
| CTO | Shared contract review, integration/API composition, this work item, M8 evidence map | v0.4 merged main | Complete diff review, narrow integration checks, traceable gate report |
| slave07 — domain/data | M2: `src/eidos/dataset/contracts.py`, `src/eidos/dataset/labels.py`, focused contract tests | This frozen policy; no M1 label run before review | Versioned `ExpressionType` and separate `MappingJudgment`/`MappingAdjudication`; independent review, exact user-evidence, unknown-reason, and registry/guideline lineage validation |
| slave03 — ingestion | M1: `src/eidos/dataset/sources.py`, `evals/fixtures/v05/sources/m1-source-record-v1.json`, focused source fixture tests | Frozen record schema `eidos.v05.source-record.v1`; top-level `source_record_id` and `conversation_group_id`; each message uses `message_id`, `content_part_id`, and zero-based `message_ordinal`; M2 before label-bearing output schema freeze | Source order/role/locale/time and exact locator preserved; only approved synthetic fixture read; existing pinned fixtures stay unchanged |
| slave04 — storage | M3/M7: `src/eidos/dataset/releases.py`, `src/eidos/dataset/rights.py`, focused lifecycle tests | Frozen M2/M1/M4 version identifiers; synthetic-only initial release | Deterministic immutable release manifest, checksum replay, source-specific rights/retention fail-closed behavior |
| slave08 — AI/evidence | M4/M6: `src/eidos/dataset/chunking.py`, `src/eidos/quality/v05_mapping_eval.py`, dedicated synthetic eval fixtures/tests | Frozen M1/M2 contract; use only existing pinned-registry concepts | Exact source-span round-trip; always persist a versioned top-1 candidate; unsupported match uses the deterministic existing candidate as low/zero-confidence non-semantic fallback with `no_supported_match` and display abstention; per-language×ExpressionType Wilson result plus separate abstention/coverage |
| slave06 — UI | M5: `prototypes/v05/`, focused UI behavior test | Frozen M2 annotation contract and M1/M4 evidence shape | Synthetic-only independent annotation/adjudication flow showing exact span/context and uncertainty; no hidden label leakage |

Contributors use isolated worktrees and own only their listed paths. The M2 contract is reviewed by CTO before dependent schema freeze. Cross-review is limited to a concrete shared-contract or evidence boundary. Integrate compatible work into one v0.5 PR; do not create a separate PR per slice.

## Validation and honest completion

Run focused checks for changed interfaces and one synthetic end-to-end path. Do not run the full suite by default. Keep operational logs/errors content-free. No personal data or new external corpus is permitted in fixtures. M6 completion requires the actual target example counts, two independent annotation records per example, adjudication, split/leakage report, and reproducible cell-level metrics; do not simulate annotators or report target counts as achieved. If human annotation or source-rights evidence is unavailable, leave that gate explicitly pending while completing independent synthetic tooling.
