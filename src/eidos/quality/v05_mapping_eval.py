"""Synthetic registry mapping candidates and held-out mapping metrics."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
import hashlib
import math
import re
from typing import Any

from eidos.dataset.contracts import (
    AdjudicationReviewState,
    EvidencePurpose,
    ExpressionType,
    SourceLocator,
    VerifiedSourceEvidence,
)
from eidos.dataset.labels import (
    Adjudication,
    HumanAnnotation,
    MappingAdjudication,
    MappingJudgment,
    validate_independent_adjudication,
    validate_independent_mapping_adjudication,
)
from eidos.dataset.chunking import ChunkSpan, SourceChunk
from eidos.dataset.sources import SourceRecord

GROUP_SPLIT_VERSION = "group-hash-sha256-v1"
MAPPER_VERSION = "synthetic-registry-mapper-v2"


class MappingDisposition(StrEnum):
    SUPPORTED = "supported"
    UNVALIDATED = "unvalidated"
    BROAD_FALLBACK = "broad_fallback"


class DatasetSplit(StrEnum):
    TRAIN = "train"
    HELD_OUT = "held_out"


@dataclass(frozen=True, slots=True)
class GroupSplitAssignment:
    conversation_group_id: str
    split: DatasetSplit
    split_version: str


@dataclass(frozen=True, slots=True)
class GroupSplitPlan:
    split_version: str
    seed: str
    held_out_fraction: float
    assignments: tuple[GroupSplitAssignment, ...]


def assign_group_splits(
    conversation_group_ids: Sequence[str],
    *,
    seed: str,
    held_out_fraction: float,
) -> GroupSplitPlan:
    """Deterministically assign groups without reading example/source content.

    SHA-256 hashes the caller-provided seed and conversation-group ID. No
    labels or source text affect assignment. This produces reproducible splits,
    not a claim that any supplied sample is representative or gold evidence.
    """
    if (
        not isinstance(conversation_group_ids, (tuple, list))
        or not conversation_group_ids
        or any(not isinstance(group_id, str) or not group_id for group_id in conversation_group_ids)
    ):
        raise ValueError("GROUP_SPLIT_IDS_INVALID")
    if not isinstance(seed, str) or not seed:
        raise ValueError("GROUP_SPLIT_SEED_REQUIRED")
    if (
        not isinstance(held_out_fraction, (int, float))
        or isinstance(held_out_fraction, bool)
        or not math.isfinite(held_out_fraction)
        or not 0 < held_out_fraction < 1
    ):
        raise ValueError("GROUP_SPLIT_FRACTION_INVALID")
    threshold = int(held_out_fraction * (1 << 256))
    assignments = tuple(
        GroupSplitAssignment(
            conversation_group_id=group_id,
            split=(
                DatasetSplit.HELD_OUT
                if int.from_bytes(
                    hashlib.sha256(
                        seed.encode("utf-8") + b"\0" + group_id.encode("utf-8")
                    ).digest(),
                    "big",
                ) < threshold
                else DatasetSplit.TRAIN
            ),
            split_version=GROUP_SPLIT_VERSION,
        )
        for group_id in sorted(set(conversation_group_ids))
    )
    return GroupSplitPlan(
        split_version=GROUP_SPLIT_VERSION,
        seed=seed,
        held_out_fraction=float(held_out_fraction),
        assignments=assignments,
    )


@dataclass(frozen=True, slots=True)
class MachineMappingCandidate:
    """Versioned top-1 output, kept distinct from human mapping judgments."""

    candidate_id: str
    example_id: str
    concept_id: str
    source_locator: SourceLocator
    source_evidence: VerifiedSourceEvidence
    phrase: str
    locale: str | None
    context_evidence: tuple[VerifiedSourceEvidence, ...]
    registry_version: str
    mapper_version: str
    match_type: str
    disposition: MappingDisposition
    lexical_overlap_score: float
    rationale: str
    coverage_gap_reason: str | None
    matched_alias: str | None
    display_abstained: bool

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value for value in (
            self.candidate_id, self.example_id, self.concept_id,
            self.registry_version, self.mapper_version, self.rationale,
        )):
            raise ValueError("MAPPING_CANDIDATE_METADATA_INVALID")
        if (
            not isinstance(self.source_locator, SourceLocator)
            or not isinstance(self.source_evidence, VerifiedSourceEvidence)
            or self.source_evidence.evidence.locator != self.source_locator
            or self.source_evidence.evidence.purpose is not EvidencePurpose.SUPPORTING
            or self.source_locator.role != "user"
            or not isinstance(self.phrase, str)
            or not self.phrase
            or hashlib.sha256(self.phrase.encode("utf-8")).hexdigest()
            != self.source_evidence.evidence.span_sha256
            or (
                self.locale is not None
                and (not isinstance(self.locale, str) or not self.locale)
            )
            or not isinstance(self.context_evidence, tuple)
            or any(
                not isinstance(item, VerifiedSourceEvidence)
                or item.evidence.purpose is not EvidencePurpose.CONTEXT_ONLY
                or item.evidence.locator.source_record_id != self.source_locator.source_record_id
                or item.evidence.locator.conversation_group_id != self.source_locator.conversation_group_id
                for item in self.context_evidence
            )
        ):
            raise ValueError("MAPPING_CANDIDATE_PROVENANCE_INVALID")
        if self.match_type not in {"exact_alias", "token_overlap", "broad_fallback"}:
            raise ValueError("MAPPING_CANDIDATE_MATCH_TYPE_INVALID")
        if not isinstance(self.disposition, MappingDisposition):
            raise ValueError("MAPPING_CANDIDATE_DISPOSITION_INVALID")
        if (
            not isinstance(self.lexical_overlap_score, (int, float))
            or isinstance(self.lexical_overlap_score, bool)
            or not math.isfinite(self.lexical_overlap_score)
            or not 0 <= self.lexical_overlap_score <= 1
        ):
            raise ValueError("MAPPING_CANDIDATE_LEXICAL_SCORE_INVALID")
        if self.coverage_gap_reason is not None and (
            not isinstance(self.coverage_gap_reason, str)
            or self.coverage_gap_reason not in {
                "ambiguous_top_candidate",
                "no_lexical_support",
                "support_unvalidated",
            }
            or not self.display_abstained
        ):
            raise ValueError("MAPPING_CANDIDATE_COVERAGE_GAP_INVALID")
        if (
            self.coverage_gap_reason is not None
            and self.disposition is not MappingDisposition.BROAD_FALLBACK
            and self.disposition is not MappingDisposition.UNVALIDATED
        ):
            raise ValueError("MAPPING_CANDIDATE_SUPPORT_UNVALIDATED")
        if (
            self.disposition is MappingDisposition.UNVALIDATED
            and self.coverage_gap_reason is None
        ):
            raise ValueError("MAPPING_CANDIDATE_COVERAGE_GAP_REQUIRED")
        if (
            self.coverage_gap_reason == "support_unvalidated"
            and (
                self.disposition is not MappingDisposition.UNVALIDATED
                or self.match_type != "token_overlap"
            )
        ):
            raise ValueError("MAPPING_CANDIDATE_SUPPORT_GAP_MISMATCH")
        if (
            self.match_type == "token_overlap"
            and (
                self.disposition is not MappingDisposition.UNVALIDATED
                or self.coverage_gap_reason not in {
                    "support_unvalidated",
                    "ambiguous_top_candidate",
                }
            )
        ):
            raise ValueError("MAPPING_CANDIDATE_TOKEN_OVERLAP_NOT_UNVALIDATED")
        if (
            self.coverage_gap_reason == "no_lexical_support"
            and self.disposition is not MappingDisposition.BROAD_FALLBACK
        ):
            raise ValueError("MAPPING_CANDIDATE_UNSUPPORTED_GAP_MISMATCH")
        if (
            self.coverage_gap_reason == "ambiguous_top_candidate"
            and (
                self.disposition is not MappingDisposition.UNVALIDATED
                or self.match_type == "broad_fallback"
            )
        ):
            raise ValueError("MAPPING_CANDIDATE_AMBIGUITY_NOT_UNVALIDATED")
        if not isinstance(self.display_abstained, bool) or not self.display_abstained:
            raise ValueError("MAPPING_CANDIDATE_DISPLAY_NOT_SUPPORTED")
        if self.disposition is MappingDisposition.BROAD_FALLBACK and (
            self.lexical_overlap_score != 0
            or self.rationale != "no_supported_match"
            or self.matched_alias is not None
            or self.match_type != "broad_fallback"
            or self.coverage_gap_reason != "no_lexical_support"
            or not self.display_abstained
        ):
            raise ValueError("MAPPING_FALLBACK_POLICY_INVALID")
        if self.matched_alias is not None and not isinstance(self.matched_alias, str):
            raise ValueError("MAPPING_CANDIDATE_ALIAS_INVALID")


@dataclass(frozen=True, slots=True)
class MappingEvalItem:
    """One held-out example with adjudicated gold and a top-1 machine result."""

    language: str
    expression_type: ExpressionType
    annotations: tuple[HumanAnnotation, HumanAnnotation]
    expression_adjudication: Adjudication
    judgments: tuple[MappingJudgment, MappingJudgment]
    adjudication: MappingAdjudication
    candidate: MachineMappingCandidate

    def __post_init__(self) -> None:
        if not isinstance(self.language, str) or not self.language:
            raise ValueError("MAPPING_EVAL_LANGUAGE_INVALID")
        if not isinstance(self.expression_type, ExpressionType):
            raise ValueError("MAPPING_EVAL_EXPRESSION_TYPE_INVALID")
        if (
            not isinstance(self.annotations, tuple)
            or len(self.annotations) != 2
            or not all(isinstance(item, HumanAnnotation) for item in self.annotations)
        ):
            raise ValueError("MAPPING_EVAL_ANNOTATIONS_REQUIRED")
        if not isinstance(self.expression_adjudication, Adjudication):
            raise ValueError("MAPPING_EVAL_EXPRESSION_ADJUDICATION_REQUIRED")
        if (
            not isinstance(self.judgments, tuple)
            or len(self.judgments) != 2
            or not all(isinstance(item, MappingJudgment) for item in self.judgments)
        ):
            raise ValueError("MAPPING_EVAL_JUDGMENTS_REQUIRED")
        if not isinstance(self.adjudication, MappingAdjudication):
            raise ValueError("MAPPING_EVAL_ADJUDICATION_REQUIRED")
        if not isinstance(self.candidate, MachineMappingCandidate):
            raise ValueError("MAPPING_EVAL_CANDIDATE_REQUIRED")
        if self.adjudication.review_state is not AdjudicationReviewState.RESOLVED:
            raise ValueError("MAPPING_EVAL_ADJUDICATION_UNRESOLVED")
        validate_independent_adjudication(self.annotations, self.expression_adjudication)
        if (
            self.expression_adjudication.expression_type is not self.expression_type
            or self.expression_adjudication.example_id != self.adjudication.example_id
            or self.expression_adjudication.source_locator != self.adjudication.source_locator
        ):
            raise ValueError("MAPPING_EVAL_EXPRESSION_LABEL_MISMATCH")
        validate_independent_mapping_adjudication(self.judgments, self.adjudication)
        if self.adjudication.example_id != self.candidate.example_id:
            raise ValueError("MAPPING_EVAL_EXAMPLE_MISMATCH")
        if self.adjudication.source_locator != self.candidate.source_locator:
            raise ValueError("MAPPING_EVAL_LOCATOR_MISMATCH")
        if self.adjudication.registry_version != self.candidate.registry_version:
            raise ValueError("MAPPING_EVAL_REGISTRY_MISMATCH")
        if _language_from_locale(self.candidate.locale) != self.language:
            raise ValueError("MAPPING_EVAL_LANGUAGE_LOCALE_MISMATCH")


@dataclass(frozen=True, slots=True)
class MappingCellResult:
    language: str
    expression_type: ExpressionType
    registry_version: str
    guideline_version: str
    mapper_version: str
    example_count: int
    source_record_count: int
    conversation_group_count: int
    precision_denominator: int
    correct_top1: int
    precision: float | None
    wilson_95_lower: float | None
    wilson_95_upper: float | None
    display_abstentions: int
    display_abstention_rate: float
    display_coverage: float


def create_mapping_candidate(
    *,
    example_id: str,
    source_record: SourceRecord,
    source_chunk: SourceChunk,
    registry: Mapping[str, Any],
    mapper_version: str = MAPPER_VERSION,
) -> MachineMappingCandidate:
    """Return the deterministic v2 lexical top-1 candidate and support gap.

    The alias-token Jaccard score is lexical only, not a calibrated probability
    or a claim of semantic similarity. Interpretation/display stays abstained.
    """
    if not isinstance(registry, Mapping):
        raise ValueError("INVALID_ULM_REGISTRY")
    version = registry.get("registry_version")
    concepts = registry.get("concepts")
    if not isinstance(version, str) or not version or not isinstance(concepts, list) or not concepts:
        raise ValueError("INVALID_ULM_REGISTRY")
    if (
        not isinstance(example_id, str)
        or not example_id
        or not isinstance(mapper_version, str)
        or not isinstance(source_record, SourceRecord)
        or not isinstance(source_chunk, SourceChunk)
    ):
        raise ValueError("INVALID_MAPPING_INPUT")
    if mapper_version != MAPPER_VERSION:
        raise ValueError("MAPPER_VERSION_UNSUPPORTED")
    if (
        source_record.source_record_id != source_chunk.source_record_id
        or source_record.conversation_group_id != source_chunk.conversation_group_id
        or not isinstance(source_chunk.primary, ChunkSpan)
    ):
        raise ValueError("MAPPING_CHUNK_SOURCE_MISMATCH")
    primary = source_chunk.primary
    evidence = primary.evidence
    if (
        evidence.purpose is not EvidencePurpose.SUPPORTING
        or evidence.locator.role != "user"
        or primary.context_only
    ):
        raise ValueError("MAPPING_SOURCE_MUST_BE_USER_SUPPORT")
    source_message = _source_message_for_span(source_record, primary)
    claim = evidence.validate_against(source_message.text)
    verified_source_evidence = evidence.verified_against(source_message.text)
    verified_context = tuple(
        span.evidence.verified_against(_source_message_for_span(source_record, span).text)
        for span in source_chunk.context
    )
    ranked_aliases: list[tuple[float, bool, str, str]] = []
    concept_ids: set[str] = set()
    claim_tokens = set(_tokens(claim))
    for concept in concepts:
        if not isinstance(concept, Mapping):
            raise ValueError("INVALID_ULM_CONCEPT")
        concept_id = concept.get("concept_id")
        aliases = concept.get("aliases")
        if not isinstance(concept_id, str) or not concept_id or concept_id in concept_ids:
            raise ValueError("INVALID_ULM_CONCEPT")
        concept_ids.add(concept_id)
        if not isinstance(aliases, list) or any(not isinstance(alias, str) or not alias for alias in aliases):
            raise ValueError("INVALID_ULM_ALIAS")
        if not aliases:
            ranked_aliases.append((0.0, False, concept_id, ""))
        for alias in aliases:
            alias_tokens = set(_tokens(alias))
            token_score = _jaccard(claim_tokens, alias_tokens)
            exact = _normalize(claim) == _normalize(alias)
            ranked_aliases.append((token_score, exact, concept_id, alias))
    if not ranked_aliases:
        raise ValueError("ULM_ALIASES_REQUIRED")

    # Jaccard over normalized word tokens is the complete ranking signal.
    # Exact normalized aliases win score ties. Concept ID and alias are final
    # deterministic tie-breaks, not semantic evidence.
    ranked_aliases.sort(
        key=lambda item: (-item[0], -int(item[1]), item[2], _normalize(item[3]), item[3]),
    )
    token_score, exact, concept_id, alias = ranked_aliases[0]
    tied_concepts = {
        candidate_concept_id
        for candidate_token_score, candidate_exact, candidate_concept_id, _ in ranked_aliases
        if (candidate_token_score, candidate_exact) == (token_score, exact)
    }
    if token_score == 0:
        coverage_gap_reason = "no_lexical_support"
        rationale = "no_supported_match"
    elif len(tied_concepts) > 1:
        coverage_gap_reason = "ambiguous_top_candidate"
        rationale = "deterministic_tie_break_after_equal_rank"
    elif not exact:
        coverage_gap_reason = "support_unvalidated"
        rationale = "registry_token_overlap"
    else:
        coverage_gap_reason = None
        rationale = "exact_registry_alias"
    common = dict(
        candidate_id=f"{example_id}:{version}:{mapper_version}:top1",
        example_id=example_id,
        source_locator=evidence.locator,
        source_evidence=verified_source_evidence,
        phrase=claim,
        locale=source_message.locale,
        context_evidence=verified_context,
        registry_version=version,
        mapper_version=mapper_version,
    )
    if token_score == 0:
        match_type = "broad_fallback"
        disposition = MappingDisposition.BROAD_FALLBACK
        matched_alias = None
    elif coverage_gap_reason is not None:
        match_type = "exact_alias" if exact else "token_overlap"
        disposition = MappingDisposition.UNVALIDATED
        matched_alias = alias
    elif exact:
        match_type = "exact_alias"
        disposition = MappingDisposition.SUPPORTED
        matched_alias = alias
    else:
        match_type = "token_overlap"
        disposition = MappingDisposition.SUPPORTED
        matched_alias = alias
    return MachineMappingCandidate(
        **common,
        concept_id=concept_id,
        disposition=disposition,
        lexical_overlap_score=token_score,
        rationale=rationale,
        coverage_gap_reason=coverage_gap_reason,
        matched_alias=matched_alias,
        match_type=match_type,
        display_abstained=True,
    )


def evaluate_explicit_mapping_cells(
    items: Sequence[MappingEvalItem],
    *,
    registry: Mapping[str, Any],
) -> tuple[MappingCellResult, ...]:
    """Score an explicitly selected sequence without asserting held-out status.

    Use ``evaluate_held_out_mapping_cells`` when the result is a held-out metric.
    """
    if not isinstance(items, (tuple, list)) or not items:
        raise ValueError("MAPPING_EVAL_ITEMS_REQUIRED")
    registry_version, concept_ids = _registry_concept_ids(registry)
    cells: dict[tuple[str, ExpressionType], list[MappingEvalItem]] = defaultdict(list)
    seen: set[str] = set()
    run_versions: set[tuple[str, str, str]] = set()
    for item in items:
        if not isinstance(item, MappingEvalItem):
            raise ValueError("MAPPING_EVAL_ITEM_INVALID")
        if item.adjudication.registry_version != registry_version:
            raise ValueError("MAPPING_EVAL_REGISTRY_MISMATCH")
        if item.candidate.concept_id not in concept_ids:
            raise ValueError("MAPPING_EVAL_CANDIDATE_CONCEPT_UNKNOWN")
        if (
            item.adjudication.expected_concept_id is not None
            and item.adjudication.expected_concept_id not in concept_ids
        ):
            raise ValueError("MAPPING_EVAL_GOLD_CONCEPT_UNKNOWN")
        run_versions.add((
            item.adjudication.registry_version,
            item.adjudication.guideline_version,
            item.candidate.mapper_version,
        ))
        example_id = item.adjudication.example_id
        if example_id in seen:
            raise ValueError("MAPPING_EVAL_EXAMPLE_DUPLICATE")
        seen.add(example_id)
        cells[(item.language, item.expression_type)].append(item)
    if len(run_versions) != 1:
        raise ValueError("MAPPING_EVAL_RUN_VERSION_MISMATCH")
    registry_version, guideline_version, mapper_version = next(iter(run_versions))

    results: list[MappingCellResult] = []
    for (language, expression_type), cell in sorted(
        cells.items(), key=lambda key: (key[0][0], key[0][1].value),
    ):
        positives = [item for item in cell if item.adjudication.expected_concept_id is not None]
        correct = sum(
            item.candidate.concept_id == item.adjudication.expected_concept_id
            for item in positives
        )
        n = len(positives)
        lower, upper = _wilson_interval(correct, n)
        abstentions = sum(item.candidate.display_abstained for item in cell)
        source_record_count = len({
            item.adjudication.source_locator.source_record_id for item in cell
        })
        conversation_group_count = len({
            item.adjudication.source_locator.conversation_group_id for item in cell
        })
        results.append(MappingCellResult(
            language=language,
            expression_type=expression_type,
            registry_version=registry_version,
            guideline_version=guideline_version,
            mapper_version=mapper_version,
            example_count=len(cell),
            source_record_count=source_record_count,
            conversation_group_count=conversation_group_count,
            precision_denominator=n,
            correct_top1=correct,
            precision=(correct / n if n else None),
            wilson_95_lower=lower,
            wilson_95_upper=upper,
            display_abstentions=abstentions,
            display_abstention_rate=abstentions / len(cell),
            display_coverage=(len(cell) - abstentions) / len(cell),
        ))
    return tuple(results)


def evaluate_held_out_mapping_cells(
    items: Sequence[MappingEvalItem],
    split_plan: GroupSplitPlan,
    *,
    registry: Mapping[str, Any],
) -> tuple[MappingCellResult, ...]:
    """Score only items whose conversation groups are assigned held out."""
    if not isinstance(split_plan, GroupSplitPlan) or not split_plan.assignments:
        raise ValueError("MAPPING_EVAL_SPLIT_PLAN_INVALID")
    group_ids = tuple(item.conversation_group_id for item in split_plan.assignments)
    if assign_group_splits(
        group_ids,
        seed=split_plan.seed,
        held_out_fraction=split_plan.held_out_fraction,
    ) != split_plan:
        raise ValueError("MAPPING_EVAL_SPLIT_PLAN_INVALID")
    assignments = {
        assignment.conversation_group_id: assignment.split
        for assignment in split_plan.assignments
    }
    for item in items:
        if not isinstance(item, MappingEvalItem):
            raise ValueError("MAPPING_EVAL_ITEM_INVALID")
        group_id = item.adjudication.source_locator.conversation_group_id
        split = assignments.get(group_id)
        if split is None:
            raise ValueError("MAPPING_EVAL_SPLIT_GROUP_MISSING")
        if split is not DatasetSplit.HELD_OUT:
            raise ValueError("MAPPING_EVAL_GROUP_NOT_HELD_OUT")
    return evaluate_explicit_mapping_cells(items, registry=registry)


def _wilson_interval(successes: int, total: int) -> tuple[float | None, float | None]:
    if total == 0:
        return None, None
    z = 1.959963984540054
    proportion = successes / total
    denominator = 1 + z * z / total
    center = (proportion + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(
        proportion * (1 - proportion) / total + z * z / (4 * total * total)
    ) / denominator
    return max(0.0, center - margin), min(1.0, center + margin)


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().casefold())


def _tokens(value: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", value.casefold(), flags=re.UNICODE))


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _registry_concept_ids(registry: Mapping[str, Any]) -> tuple[str, set[str]]:
    if not isinstance(registry, Mapping):
        raise ValueError("INVALID_ULM_REGISTRY")
    version = registry.get("registry_version")
    concepts = registry.get("concepts")
    if not isinstance(version, str) or not version or not isinstance(concepts, list) or not concepts:
        raise ValueError("INVALID_ULM_REGISTRY")
    concept_ids: set[str] = set()
    for concept in concepts:
        if not isinstance(concept, Mapping):
            raise ValueError("INVALID_ULM_CONCEPT")
        concept_id = concept.get("concept_id")
        if not isinstance(concept_id, str) or not concept_id or concept_id in concept_ids:
            raise ValueError("INVALID_ULM_CONCEPT")
        concept_ids.add(concept_id)
    return version, concept_ids


def _source_message_for_span(source_record: SourceRecord, span: ChunkSpan):
    locator = span.evidence.locator
    if (
        locator.source_record_id != source_record.source_record_id
        or locator.conversation_group_id != source_record.conversation_group_id
        or locator.message_ordinal >= len(source_record.messages)
    ):
        raise ValueError("MAPPING_SPAN_SOURCE_MISMATCH")
    message = source_record.messages[locator.message_ordinal]
    if (
        message.message_id != locator.message_id
        or message.content_part_id != locator.content_part_id
        or message.role != locator.role
        or message.source_time != locator.source_time
        or message.locale != span.locale
    ):
        raise ValueError("MAPPING_SPAN_SOURCE_MISMATCH")
    return message


def _language_from_locale(locale: str | None) -> str:
    if not isinstance(locale, str) or not locale:
        raise ValueError("MAPPING_EVAL_SOURCE_LOCALE_REQUIRED")
    language = locale.replace("_", "-").split("-", 1)[0].lower()
    if not re.fullmatch(r"[a-z]{2,3}", language):
        raise ValueError("MAPPING_EVAL_SOURCE_LOCALE_INVALID")
    return language
