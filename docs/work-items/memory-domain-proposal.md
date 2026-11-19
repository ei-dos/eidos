# Memory domain proposal: temporal observations, duplicates, and conflicts

## Status and scope

**Status:** Proposal for integrator review; no policy or schema change is approved by this document.

This proposal describes a minimal memory-domain layer over canonical contract v1. It is limited to temporal interpretation, version relationships, duplicate hypotheses, and conflicting observations. It does not define a person score, a fixed personality type, or an automatic resolution of a person's meaning.

Canonical v1 remains authoritative for its existing decisions: the twelve stable dimension IDs, typed `event_time`, `observed_at` and `recorded_at`, append-only user annotations, evidence links, and versioned extraction runs. This proposal does not change those records or their schemas.

## Boundary and dependencies

- **Ingestion** owns source parsing, ordering, source locators, exact source text, and message identity inputs. It does not decide valid time or whether claims are duplicates.
- **Observations** owns machine-generated candidates, epistemic type, confidence, evidence spans, and evidence validation. A candidate is not a settled memory or a user-authored interpretation.
- **Memory** owns relationships among observations over time: temporal applicability, duplicate hypotheses, conflict grouping, and explicit supersession semantics once approved.
- **Storage** persists these concepts, enforces tenant ownership, and coordinates lineage and deletion. It should not infer memory meaning from database ordering.
- **Retrieval/API** presents evidence, time, status, and uncertainty so a person can inspect and interpret records. It should not collapse disagreement to one authoritative trait.

Memory depends on canonical v1 IDs, `user_id`, `schema_version`, candidate IDs, evidence IDs, typed event times, and annotation history. Any persisted memory records or fields require a separately reviewed contract version or migration.

## Minimal domain concepts

These are conceptual entities; names and shapes are not approved schema fields.

| Concept | Purpose | Minimum information to preserve |
| --- | --- | --- |
| Observation reference | Points to an immutable candidate or user-authored interpretation | Entity ID, author/source kind, lineage, contract version |
| Temporal assertion | Describes when a claim applies, separately from when it was observed and stored | Typed bounds or unknown, precision, source expression, time basis, uncertainty |
| Observation relation | Records a non-destructive relationship between two observations | Endpoints, relation kind, provenance, creation time, status and rationale |
| Conflict group | Makes incompatible or tension-bearing claims visible together | Member references, scope/context if known, evidence links, unresolved/resolved state |
| Interpretation revision | Captures a user-authored review or edit without mutating the candidate | Annotation ID/revision, explicit evidence links, optional supersedes link |

An absent value means “not represented or not known”; it must not be filled by a default personality label, dimension score, or invented timestamp. The twelve dimensions remain a navigation coordinate system, not an obligation to populate every coordinate.

## Time semantics for decision

Canonical `event_time` says when the source message or candidate describes an event. `observed_at` says when EIDOS observed/imported the source, and `recorded_at` says when a record was persisted. These clocks are distinct and must not be substituted for each other.

The remaining design question is **valid time**: the time span for which an observation is considered applicable. A candidate's event time is not automatically its valid time. A message such as “I prefer quiet places” may describe a current preference without a defensible start date or end date.

Options for the integrator:

1. **Explicit valid-time assertion (recommended for review):** represent `known interval`, `known start`, `known end`, or `unknown`, with precision and uncertainty. Create it only when source evidence supports applicability; do not derive it mechanically from message timestamps.
2. **No separate valid-time in the first memory slice:** retain canonical event time and observation/recording times, and leave applicability unknown until a user or later evidence clarifies it.
3. **Derived validity proposal:** allow a model to suggest a valid-time hypothesis, but keep it explicitly tentative, provenance-linked, and separate from the settled user interpretation.

For all options, preserve uncertainty and original time expression. A range remains a range; an unknown time remains unknown. Do not convert “last summer” to exact dates without an agreed locale/calendar policy and explicit uncertainty rules.

## Duplicate semantics for decision

Two claims can be textually similar yet refer to separate events, contexts, or periods. Deduplication must therefore be represented as a relationship, not destructive row removal or source-evidence merging.

Proposed relation vocabulary:

- `duplicate`: evidence supports that two observation records express the same claim instance under an agreed criterion.
- `possible_duplicate`: records may refer to the same claim instance, but identity is uncertain or context is incomplete.
- `distinct`: a reviewed relation records that similar claims refer to separate instances or contexts.

Each relation should retain its endpoints, who/what proposed or reviewed it, rationale or evidence references, timestamp, and status. It must never discard either source candidate, evidence span, or user annotation.

Open choices: whether exact canonical claim equality is sufficient for an automatic `duplicate`; whether a duplicate relation is symmetric and scoped to a user, dimension, time interval, or context; whether relations can be retracted or revised only by appending a new relation status; and how user confirmation is represented. Identical source upload handling is a separate import policy and must not be conflated with observation-level duplicates.

## Conflict semantics for decision

Different observations can be contradictory, context-dependent, or simply describe change over time. A conflict group should be a review aid, not a verdict that one statement is false.

Proposed minimum behavior:

- Preserve every member observation and its own source, evidence, time, uncertainty, author kind, and review history.
- Record a conflict hypothesis with its proposer, rationale/evidence references, known context/time scope, and unresolved/reviewed status.
- Permit multiple observations to remain simultaneously visible. Newer `recorded_at`, higher model confidence, or a later extraction run does not automatically resolve the conflict or supersede an earlier observation.
- If the person supplies an interpretation, record it as a distinct user-authored revision/annotation with explicitly attached evidence; do not rewrite the candidate.

Open choices: whether `conflict` is a binary relation or a group of three or more observations; whether incompatible claims in non-overlapping valid-time intervals are conflicts or ordinary change; what review actions close a conflict group; and whether the user can mark a conflict as contextual, resolved, or still meaningful.

## Versioning and supersession semantics for decision

Canonical extraction replay creates a new run when the approved idempotency tuple changes and does not overwrite prior outputs. User annotations are append-only with per-candidate revisions. These are existing v1 commitments.

For memory-level versions, distinguish at least:

- **Reprocessing:** a new extraction run and new candidate set; it does not alter earlier records.
- **Annotation revision:** a new append-only user annotation that may supersede a prior annotation revision under v1 semantics.
- **Memory supersession:** a proposed explicit relation saying that a later interpretation replaces an earlier interpretation for a stated scope. It must not imply source deletion or erase the earlier history.

Open choices: whether a user `accept` creates a durable canonical interpretation or only a review state; how an edited interpretation relates to its candidate beyond the existing annotation link; whether supersession is restricted to user-authored interpretations; and how partial scope changes (for example, “this changed after moving”) are expressed. No candidate should be marked `superseded` merely because a later candidate exists; a causal/review decision is needed.

## Synthetic examples for review

These examples are conceptual and intentionally do not prescribe JSON fields.

1. **Change over time:** In March, a person says they prefer working in groups; in October, they say they now prefer working alone. Keep both observations, timestamps, evidence, and uncertain applicability. They may represent change, context, or a conflict; the system should not select one based on recency alone.
2. **Possible duplicate:** Two separate messages say “I want to learn Korean.” Link as `possible_duplicate` if they may be a repeated expression of one goal. Preserve both source messages and evidence. A later user review may confirm same goal or distinguish separate intentions.
3. **Contextual tension:** A person says they enjoy spontaneous travel, but also says they need detailed plans when traveling with family. Preserve both and the distinct contexts. Do not label the person inconsistent or force a single preference.
4. **Uncertain valid time:** A message says “I have been interested in astronomy since school.” Keep the source expression and an imprecise or unknown start bound; do not invent a school year or date.
5. **User correction:** An AI candidate infers “values career advancement.” The person edits it to “I want meaningful work even when it limits promotion.” Store the model candidate and user wording separately. Candidate evidence is not silently inherited by the edit; the user may explicitly attach or confirm evidence.

## Questions for integrator and project owner

1. Does v1 remain the only common contract for the synthetic slice, with memory semantics documented conceptually until a separately approved v2 is needed?
2. Should the first memory slice represent valid time, or leave applicability unknown unless explicit evidence supports it?
3. What evidence threshold, if any, permits automatic `duplicate`; should automation emit only `possible_duplicate` pending user review?
4. Should conflict be a relation or a group, and can time/context differences make apparently opposing claims compatible?
5. What actions can explicitly resolve, contextualize, or reopen a conflict, and are those actions always user-authored?
6. Which user annotation actions establish an interpretation, and what precisely does an annotation's `supersedes_annotation_id` mean when multiple branches or revisions exist?
7. Are duplicate/conflict proposals by AI allowed in the synthetic slice, and if so, what candidate/provenance boundary prevents them from appearing as settled memory?
8. What is the first query/retrieval behavior expected across multiple valid-time hypotheses, conflicts, and old versions?

## Acceptance boundary

Before implementation, the integrator should approve the selected semantics and identify whether canonical schema changes are needed. Storage, observations, ingestion, and retrieval owners should review their dependencies. Until then, this document is a design proposal only; no memory code, shared contract, or fixture is changed by it.
