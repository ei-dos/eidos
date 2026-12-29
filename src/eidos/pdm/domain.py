"""Immutable PDM observations and memberships for validated source evidence.

These types retain evidence lineage and source-time state. They do not persist
data, infer PDM slots, or replace an observation when HLM has no resolution.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal

from eidos.hlm import (
    HLMExclusion,
    HLMResolution,
    ResolverResult,
)
from eidos.ingestion.parser import EvidenceSpan, IngestedMessage, validate_evidence_span

MULTI_SIMILARITY_CROSSWALK_VERSION = "pdm-crosswalk:approved-catalog-resemblance:v4"
MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION = "pdm-crosswalk:approved-catalog-resemblance:v5"
MAX_RESEMBLANCE_CELLS = 10
RELATIVE_RESEMBLANCE_FLOOR = 0.80

TimeState = Literal["known", "unknown"]
UnassignedReason = Literal["unsupported", "ambiguous", "unreviewed"]
Resolver = Callable[[str, str], ResolverResult]

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_UNASSIGNED_REASONS = frozenset({"unsupported", "ambiguous", "unreviewed"})
_UNSET = object()


def _required_text(value: object, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")


@dataclass(frozen=True, slots=True)
class Observation:
    """A user-authored observation tied to one validated source evidence span."""

    observation_id: str
    observation_version: str
    observation_type: str
    evidence_id: str
    source_id: str
    source_revision: str
    source_message_id: str
    source_message_locator: str
    content_part_id: str
    source_role: Literal["user"]
    evidence_start: int
    evidence_end: int
    evidence_sha256_utf8: str
    source_time_original: str | None
    source_time_zone: str | None
    source_time_utc: str | None
    source_time_state: TimeState
    hlm_resolution: HLMResolution | None = None
    attributed_speaker: str | None = None
    user_adopted: bool = False
    adoption_context: str | None = None

    def __post_init__(self) -> None:
        for label in (
            "observation_id",
            "observation_version",
            "observation_type",
            "evidence_id",
            "source_id",
            "source_revision",
            "source_message_id",
            "source_message_locator",
            "content_part_id",
        ):
            _required_text(getattr(self, label), label)
        if self.source_role != "user":
            raise ValueError("PDM observations require user-authored evidence")
        if (
            isinstance(self.evidence_start, bool)
            or not isinstance(self.evidence_start, int)
            or isinstance(self.evidence_end, bool)
            or not isinstance(self.evidence_end, int)
            or self.evidence_start < 0
            or self.evidence_end <= self.evidence_start
        ):
            raise ValueError("evidence offsets must be a non-empty half-open span")
        if not isinstance(self.evidence_sha256_utf8, str) or not _SHA256_RE.fullmatch(
            self.evidence_sha256_utf8
        ):
            raise ValueError("evidence_sha256_utf8 must be a lowercase SHA-256 digest")

        if self.source_time_state == "known":
            _required_text(self.source_time_original, "source_time_original")
            _required_text(self.source_time_utc, "source_time_utc")
            if self.source_time_zone is not None:
                _required_text(self.source_time_zone, "source_time_zone")
        elif self.source_time_state == "unknown":
            if any(
                value is not None
                for value in (
                    self.source_time_original,
                    self.source_time_zone,
                    self.source_time_utc,
                )
            ):
                raise ValueError("unknown source time must remain fully unknown")
        else:
            raise ValueError("source_time_state must be 'known' or 'unknown'")

        if self.hlm_resolution is not None:
            if not isinstance(self.hlm_resolution, HLMResolution):
                raise TypeError("hlm_resolution must be an HLMResolution or None")
            if self.hlm_resolution.evidence_id != self.evidence_id:
                raise ValueError("HLM resolution must reference the same evidence_id")
        if self.attributed_speaker is not None:
            _required_text(self.attributed_speaker, "attributed_speaker")
        if not isinstance(self.user_adopted, bool):
            raise ValueError("user_adopted must be a boolean")
        if self.user_adopted:
            if self.attributed_speaker is None:
                raise ValueError("user adoption requires preserved quote attribution")
            _required_text(self.adoption_context, "adoption_context")
        elif self.adoption_context is not None:
            raise ValueError("adoption_context requires explicit user adoption")
        if (
            self.attributed_speaker is not None
            and not self.user_adopted
            and self.observation_type == "direct_user"
        ):
            raise ValueError("an unadopted quote cannot be a direct user observation")


@dataclass(frozen=True, slots=True)
class Membership:
    """A versioned observation-to-slot assignment with an explicit weight."""

    observation_id: str
    slot_id: str
    map_version: str
    crosswalk_version: str
    reason: str
    weight: float
    cosine_similarity: float | None = None
    model_revision: str | None = None
    embedding_version: str | None = None
    rule_sha256: str | None = None

    def __post_init__(self) -> None:
        for label in (
            "observation_id",
            "slot_id",
            "map_version",
            "crosswalk_version",
            "reason",
        ):
            _required_text(getattr(self, label), label)
        if isinstance(self.weight, bool) or not isinstance(self.weight, (int, float)):
            raise ValueError("membership weight must be a finite number in [0, 1]")
        try:
            finite = math.isfinite(float(self.weight))
        except (OverflowError, ValueError):
            finite = False
        if not finite or not 0 <= self.weight <= 1:
            raise ValueError("membership weight must be a finite number in [0, 1]")
        provenance = (self.cosine_similarity, self.model_revision, self.embedding_version, self.rule_sha256)
        if any(value is not None for value in provenance):
            if (isinstance(self.cosine_similarity, bool)
                    or not isinstance(self.cosine_similarity, (int, float))
                    or not math.isfinite(self.cosine_similarity)
                    or not -1 <= self.cosine_similarity <= 1):
                raise ValueError("accepted similarity must be a finite original cosine")
            _required_text(self.model_revision, "model_revision")
            _required_text(self.embedding_version, "embedding_version")
            if not isinstance(self.rule_sha256, str) or not _SHA256_RE.fullmatch(self.rule_sha256):
                raise ValueError("accepted matching rule digest is required")


@dataclass(frozen=True, slots=True)
class Unassigned:
    """An observation retained without a slot membership."""

    observation_id: str
    reason: UnassignedReason

    def __post_init__(self) -> None:
        _required_text(self.observation_id, "observation_id")
        if not isinstance(self.reason, str) or self.reason not in _UNASSIGNED_REASONS:
            raise ValueError("unassigned reason must be unsupported, ambiguous, or unreviewed")


def validated_user_evidence_text(message: IngestedMessage, span: EvidenceSpan) -> str:
    """Validate the exact user-authored source slice before HLM or PDM uses it."""
    if message.role != "user":
        raise ValueError("evidence requires a user-authored message")
    if message.source_message_id != span.source_message_id:
        raise ValueError("evidence span must belong to the supplied source message")
    part = next(
        (item for item in message.content_parts if item.get("content_part_id") == span.content_part_id),
        None,
    )
    if part is None or part.get("type") != "text" or not isinstance(part.get("text"), str):
        raise ValueError("evidence span must reference a text part in the supplied message")
    if not validate_evidence_span(part["text"], span, role="user"):
        raise ValueError("evidence span failed source slice or digest validation")
    return span.text


def observation_from_evidence(
    message: IngestedMessage,
    span: EvidenceSpan,
    *,
    observation_id: str,
    observation_type: str,
    observation_version: str,
    source_id: str,
    source_revision: str,
    resolver: Resolver | None = None,
    precomputed_resolution: ResolverResult | None | object = _UNSET,
    attributed_speaker: str | None = None,
    user_adopted: bool = False,
    adoption_context: str | None = None,
) -> Observation | None:
    """Build an observation after source-role exclusion and evidence validation.

    Non-user messages are excluded before the optional HLM resolver is called.
    An unadopted quote is retained as ``quoted_context`` with its attribution,
    but is never sent to the resolver. A resolver exclusion returns ``None``.
    An absent or abstaining HLM result never discards otherwise valid evidence.
    The application may pass a precomputed HLM result. PDM domain calculation
    never executes an embedding model. No fixture resolver is selected by default.
    """
    if message.role != "user":
        return None
    if not isinstance(user_adopted, bool):
        raise ValueError("user_adopted must be a boolean")
    if precomputed_resolution is not _UNSET and resolver is not None:
        raise ValueError("precomputed HLM cannot be combined with another resolver")
    for value, label in (
        (observation_id, "observation_id"),
        (observation_type, "observation_type"),
        (observation_version, "observation_version"),
        (source_id, "source_id"),
        (source_revision, "source_revision"),
    ):
        _required_text(value, label)
    if user_adopted:
        if attributed_speaker is None:
            raise ValueError("user adoption requires a quoted speaker")
        _required_text(adoption_context, "adoption_context")
    elif adoption_context is not None:
        raise ValueError("adoption_context requires explicit user adoption")
    unadopted_quote = attributed_speaker is not None and not user_adopted
    if attributed_speaker is not None:
        _required_text(attributed_speaker, "attributed_speaker")
    validated_user_evidence_text(message, span)

    effective_type = "quoted_context" if unadopted_quote else observation_type
    resolution: HLMResolution | None = None
    if unadopted_quote and precomputed_resolution not in (_UNSET, None):
        raise ValueError("unadopted quote cannot have a precomputed HLM result")
    if not unadopted_quote:
        result = (
            precomputed_resolution if precomputed_resolution is not _UNSET
            else resolver(span.evidence_id, message.role) if resolver is not None
            else None
        )
        if isinstance(result, HLMExclusion):
            return None
        if result is not None and not isinstance(result, HLMResolution):
            raise TypeError("resolver must return HLMResolution or HLMExclusion")
        if result is not None and result.evidence_id != span.evidence_id:
            raise ValueError("resolver result must reference the same evidence_id")
        resolution = result

    time_state: TimeState = "known" if message.source_time_utc is not None else "unknown"
    return Observation(
        observation_id=observation_id,
        observation_version=observation_version,
        observation_type=effective_type,
        evidence_id=span.evidence_id,
        source_id=source_id,
        source_revision=source_revision,
        source_message_id=message.source_message_id,
        source_message_locator=message.locator,
        content_part_id=span.content_part_id,
        source_role="user",
        evidence_start=span.start,
        evidence_end=span.end,
        evidence_sha256_utf8=span.sha256_utf8,
        source_time_original=message.source_time_original,
        source_time_zone=message.source_time_zone,
        source_time_utc=message.source_time_utc,
        source_time_state=time_state,
        hlm_resolution=resolution,
        attributed_speaker=attributed_speaker,
        user_adopted=user_adopted,
        adoption_context=adoption_context,
    )


def validate_memberships(
    memberships: Iterable[Membership], *, unassigned: Iterable[Unassigned] = ()
) -> None:
    """Validate uniqueness and overlap per observation/map/crosswalk version pair."""
    seen: set[tuple[str, str, str, str]] = set()
    weights: defaultdict[tuple[str, str, str], list[float]] = defaultdict(list)
    resemblance_scores: defaultdict[tuple[str, str, str], list[float]] = defaultdict(list)
    unassigned_ids: set[str] = set()
    for item in unassigned:
        if not isinstance(item, Unassigned):
            raise TypeError("unassigned entries must be Unassigned values")
        if item.observation_id in unassigned_ids:
            raise ValueError(f"duplicate unassigned observation: {item.observation_id}")
        unassigned_ids.add(item.observation_id)

    for membership in memberships:
        if not isinstance(membership, Membership):
            raise TypeError("memberships must contain Membership values")
        if membership.observation_id in unassigned_ids:
            raise ValueError("an unassigned observation cannot have a membership")
        key = (
            membership.observation_id,
            membership.slot_id,
            membership.map_version,
            membership.crosswalk_version,
        )
        if key in seen:
            raise ValueError("duplicate membership for observation, slot, and versions")
        seen.add(key)
        version_pair = (
            membership.observation_id,
            membership.map_version,
            membership.crosswalk_version,
        )
        weights[version_pair].append(float(membership.weight))
        if membership.crosswalk_version in {MULTI_SIMILARITY_CROSSWALK_VERSION, MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION}:
            if membership.weight != 1.0 or membership.cosine_similarity is None or round(100 * membership.cosine_similarity) <= 0:
                raise ValueError("multi-resemblance requires an independent positive similarity")
            resemblance_scores[version_pair].append(membership.cosine_similarity)

    for version_pair, values in weights.items():
        if version_pair in resemblance_scores:
            scores = resemblance_scores[version_pair]
            if len(scores) > MAX_RESEMBLANCE_CELLS or min(scores) < max(scores) * RELATIVE_RESEMBLANCE_FLOOR:
                raise ValueError("multi-resemblance candidate limit or relative floor exceeded")
            continue
        if math.fsum(values) > 1:
            observation_id, map_version, crosswalk_version = version_pair
            raise ValueError(
                "membership overlap exceeds 1 for "
                f"observation/map/crosswalk version: {observation_id}/{map_version}/{crosswalk_version}"
            )
