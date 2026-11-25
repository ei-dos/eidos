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

## Proposed first slice: read stored observations over time

### Sequence and prerequisite

This work should start **after the storage MVP has landed and its repository interfaces are stable**. Storage must first persist and return canonical v1 `Message`, `ObservationCandidate`, `EvidenceSpan`, and `UserAnnotation` records with tenant ownership checks, stable IDs, lineage, and deletion behavior. Memory should consume those repository interfaces; it must not read storage tables directly or create a parallel persistence model.

The initial memory slice is a read-only, deterministic projection over stored v1 records. It groups records for a user-selected dimension or topic and orders them by the available temporal evidence while keeping each candidate and user annotation distinct. It does not infer a single current state, merge claims, or modify review status. A later write-capable memory model depends on the decisions and contract review listed below.

### M1 source-time and data-scope gate

The [MoonPhase draft](https://app.notion.com/p/4223269b1acd8050ae8fdbc706188005) specifies source-message time as the default timeline clock and keeps it separate from text-derived event time and system processing time. Canonical contract v1 has `Message.event_time`, `observed_at`, and `recorded_at`, but no source-message timestamp. The M1 plan also records source-message-time preservation as an adapter gap. Therefore `project_timeline` sorting by candidate `event_time` is only an event-time ordering; it must not be described as the MoonPhase source-message timeline.

Memory must not substitute candidate/message `event_time`, conversation time, `created_at`, `observed_at`, or `recorded_at` for a missing source-message timestamp. The read model cannot provide the specified source-time timeline until the ingestion/storage boundary supplies a separately named, precision-preserving source-message time through an approved contract or an explicitly reviewed non-persisted read-model input. Adding a timestamp field to canonical v1 is not authorized by this proposal.

The [current data-scope decision](../decisions/0003-current-data-scope-and-acceptance-gates.md) permits only metadata and timestamp-field validation for actual user-provided OpenAI exports; it prohibits conversation-text inspection, analysis, upload, or persistence. The current memory projection searches candidate claims, annotation text, and source-message text, so it is limited to synthetic fixtures unless and until the required safety gates and data scope are approved. M1 acceptance must not treat this synthetic-only projection as processing-ready for real user exports.

### What canonical v1 can represent

Without changing canonical v1, the first slice can:

- Preserve and display the twelve registered dimension IDs, including unclassified candidates as unclassified.
- Distinguish message/candidate `event_time`, import/message `observed_at`, and entity `recorded_at` as separate available clocks; retain typed precision, source expression, bounds, and unknown event time already provided by v1.
- Order results using a documented query ordering (event-time bounds when known, then recorded time as a stable fallback) while visibly marking unknown or overlapping times as uncertain. This is a presentation ordering, not a claim about when a trait became valid.
- Keep extraction runs, observation candidates, evidence spans, and user annotations linked by their existing IDs and provenance. Show epistemic type, confidence when present, candidate status, and explicit annotation evidence links.
- Show multiple candidates and annotations side by side, including apparently inconsistent claims, without resolving them. The user remains the interpreter.
- Replay/read the same stored inputs deterministically and honor storage's user scoping and deletion results.

These are read/query behaviors over existing records; they do not create persisted memory assertions. A candidate's `event_time` is not valid time. Annotation `supersedes_annotation_id` applies only to annotation history under the approved v1 definition; it does not mean one observation candidate supersedes another.

### What requires a separately reviewed contract or migration

The following require explicit domain decisions and a reviewed versioned contract/migration before they are persisted or treated as canonical:

- A separate valid-time assertion, including its time basis, partial bounds, uncertainty, provenance, and author/review status.
- Durable `duplicate`, `possible_duplicate`, or `distinct` relations, their symmetry/scope, review lifecycle, and any automatic decision criteria.
- Durable conflict relations or multi-member conflict groups, including context/time scope, provenance, and resolution/reopening states.
- Memory-level supersession between candidates or interpretations, its scope, branching rules, and which actor may assert it. Do not overload `candidate_status: superseded` or annotation supersession without defining their semantics.
- Any new user interpretation entity beyond the existing append-only `UserAnnotation`, or a reinterpretation of `accept`, `edit`, `hold`, or `reject` as a canonical memory state.
- Policies that infer a current preference, resolve a conflict from recency/confidence, merge provenance, or assign a single dimension score/type.

If these are explored only as transient, clearly labeled hypotheses in a future prototype, they still need agreed behavior and evaluation, and must not be presented as persisted or user-confirmed truth. The first slice should avoid generating them until the integrator selects scope.

### Candidate first-value hypothesis for M2 validation

This is a research hypothesis, not an approved MVP choice. M2 should validate the user problem, current alternative, data-upload concerns, and expected self-understanding value before selecting the first result experience. One candidate scenario is **“Show me how my stated goals have appeared over time.”** The user selects the `goals_aspirations` dimension; the view returns matching v1 candidates and any linked user annotations in temporal order. Each item exposes its source time expression and precision (or unknown), observed/recorded times separately, evidence reference, epistemic type, confidence if present, review action/status, and whether the wording is AI-generated or user-authored. If two items appear to disagree, both remain visible with their evidence and dates; the view does not label either one correct or claim that the later recorded item replaced the earlier one. The user can inspect source evidence and make their own interpretation.

This scenario is intentionally limited to retrieval from stored v1 records. Persisting a new user interpretation or changing a review action remains the existing annotation workflow and is not expanded by this memory slice.

### Synthetic acceptance cases

The storage and memory owners should agree on fixture IDs and repository interfaces before implementation. The following cases define observable behavior, not new schema fields:

1. **Different clocks:** A candidate has an event time in January, its source is observed in March, and the candidate is recorded in April. The query displays all available times in their distinct roles and does not substitute March or April for event time.
2. **Unknown/partial time:** One candidate has unknown event time; another has a year-precision period. Both are returned. The partial/unknown expressions remain intact, the UI marks their order as uncertain, and no exact date is fabricated.
3. **Apparent change:** Two supported goal candidates from different dates say that the person wanted to travel alone and later wanted to travel with friends. Both candidates and their own evidence remain visible; the newer one does not auto-supersede the earlier one.
4. **Contextual tension:** A preference candidate says the person likes spontaneous plans; another says they need advance planning for family travel. Both are returned with their separate evidence and available context; the system does not deduplicate or label the person inconsistent.
5. **AI versus user wording:** An inference candidate and a user-edited annotation are shown as different authorship types. The annotation shows only evidence explicitly linked to it; the candidate's evidence is not inherited silently.
6. **Tenant/deletion boundary:** A query returns only records belonging to the authorized user. After storage reports deletion for the synthetic import and its descendants, the same query no longer returns those records.
7. **Stable replay:** Given the same stored v1 records and query parameters, projection ordering and displayed uncertainty are deterministic; no write or mutation occurs.

Do not treat cases 3–4 as requiring conflict groups or case 5 as requiring memory-level supersession. They validate safe display of existing v1 evidence. Any test that creates persisted duplicate/conflict/valid-time/supersession records belongs to a later reviewed contract slice.

### Remaining decisions and handoff

Before implementation, the integrator should confirm the storage prerequisite/interfaces and the read-only v1 scope, and choose the ordering behavior for partially overlapping/unknown event times. The M1 source-time timeline remains blocked on an approved source-message-time input at the ingestion/storage boundary; no existing v1 clock may stand in for it. Actual OpenAI export content remains outside memory processing under the current data-scope decision. The owner should separately decide whether to authorize a later contract proposal for valid time, duplicates, conflicts, and memory supersession. These questions remain open; this brief recommends no automatic duplicate threshold, conflict resolution policy, or canonical current-state interpretation.
