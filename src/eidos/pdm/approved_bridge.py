"""Pure E92 bridge for one PM01-approved synthetic HLM/PDM meaning."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256
import math
from pathlib import Path
from typing import Literal

from eidos.hlm.embedding import MODEL_REVISION
from eidos.hlm.resolver import (
    CONTROL_PREFERENCE_CATALOG_VERSION,
    CONTROL_PREFERENCE_CONCEPT,
    CONTROL_PREFERENCE_RESOLVER_VERSION,
)
from eidos.pdm.crosswalk import CrosswalkProjection
from eidos.pdm.domain import Membership, Observation, Unassigned, validate_memberships
from eidos.pdm.meaning_catalog import (
    APPROVED_CANDIDATE_VERSION,
    APPROVED_MAP_VERSION,
    ApprovedCatalog,
    load_approved_catalog,
)


APPROVED_MEANING_ID = "pdm:v0.7-m4/preferences/r01/m001"
APPROVED_DEFINITION_SHA256 = "2d0d603b1e1fc1221ae5ca6da149663b6c6e07fd0d62ac604e0368c07b22c5c4"
APPROVED_RULE_SHA256 = "b4501f89991265c9ebbd1780a62c8dc53dda3c9fa12f2faead9c81b7f8d141d8"
BRIDGE_OBSERVATION_VERSION = "pdm-observation-rule:v0.7-m5-control-preference:v1"
BRIDGE_CROSSWALK_VERSION = "pdm-crosswalk:v0.7-m5-control-preference:v1"
MIN_COSINE_SIMILARITY = 0.60


@dataclass(frozen=True, slots=True)
class ApprovedMeaningHit:
    """A retrieval candidate, never a direct match or an assignment by itself."""

    observation_id: str
    evidence_id: str
    meaning_id: str
    definition_sha256: str
    map_version: str
    model_revision: str
    cosine_similarity: float
    match_kind: Literal["candidate"]

    def __post_init__(self) -> None:
        for label in ("observation_id", "evidence_id", "meaning_id", "definition_sha256",
                      "map_version", "model_revision"):
            if not isinstance(getattr(self, label), str) or not getattr(self, label).strip():
                raise ValueError(f"{label} must be non-empty")
        if self.match_kind != "candidate":
            raise ValueError("vector result must remain a candidate")
        if (isinstance(self.cosine_similarity, bool)
                or not isinstance(self.cosine_similarity, (int, float))
                or not math.isfinite(self.cosine_similarity)
                or not -1.0 <= self.cosine_similarity <= 1.0):
            raise ValueError("cosine_similarity must be finite and unscaled in [-1, 1]")


@dataclass(frozen=True, slots=True)
class VerifiedEvidenceEligibility:
    """Current rights/selection facts supplied by the authorized application boundary."""

    observation_id: str
    evidence_id: str
    source_id: str
    source_revision: str
    source_message_id: str
    content_part_id: str
    evidence_start: int
    evidence_end: int
    evidence_sha256_utf8: str
    rights_current: bool
    selection_current: bool

    def __post_init__(self) -> None:
        for label in ("observation_id", "evidence_id", "source_id", "source_revision",
                      "source_message_id", "content_part_id", "evidence_sha256_utf8"):
            if not isinstance(getattr(self, label), str) or not getattr(self, label).strip():
                raise ValueError(f"{label} must be non-empty")
        if (type(self.evidence_start) is not int or type(self.evidence_end) is not int
                or self.evidence_start < 0 or self.evidence_end <= self.evidence_start):
            raise ValueError("eligibility requires an exact non-empty evidence span")
        if not isinstance(self.rights_current, bool) or not isinstance(self.selection_current, bool):
            raise ValueError("rights_current and selection_current must be booleans")


def _approved_target(catalog: ApprovedCatalog) -> None:
    trusted = load_approved_catalog(Path(__file__).resolve().parents[3]
                                    / "docs/ontology/base-meanings")
    if (not isinstance(catalog, ApprovedCatalog)
            or catalog != trusted
            or catalog.candidate_version != APPROVED_CANDIDATE_VERSION
            or catalog.map_version != APPROVED_MAP_VERSION
            or catalog.approved_count != 10800
            or len(catalog.meanings) != 10800):
        raise ValueError("the exact approved M4 catalog is required")
    targets = [meaning for meaning in catalog.meanings if meaning.production_id == APPROVED_MEANING_ID]
    if (len(targets) != 1 or targets[0].map_version != catalog.map_version
            or targets[0].definition_sha256 != APPROVED_DEFINITION_SHA256
            or sha256(targets[0].definition.encode("utf-8")).hexdigest() != APPROVED_DEFINITION_SHA256
            or targets[0].rule_sha256 != APPROVED_RULE_SHA256):
        raise ValueError("approved control-preference meaning identity differs")


def _reason(observation: Observation) -> Literal["unsupported", "ambiguous", "unreviewed"]:
    resolution = observation.hlm_resolution
    if resolution is None:
        return "unreviewed"
    if resolution.reason_code in ("ambiguous", "conflicting"):
        return "ambiguous"
    if (resolution.catalog_version != CONTROL_PREFERENCE_CATALOG_VERSION
            or resolution.resolver_version != CONTROL_PREFERENCE_RESOLVER_VERSION):
        return "unreviewed"
    return "unsupported"


def project_approved_control_preference(
    observations: Iterable[Observation],
    catalog: ApprovedCatalog,
    *,
    candidates: Mapping[str, ApprovedMeaningHit],
    eligibility: Mapping[str, VerifiedEvidenceEligibility],
) -> CrosswalkProjection:
    """Assign only when one supported HLM result and one exact candidate coexist.

    The caller must verify current rights and selection from authoritative state;
    this pure function checks that those facts bind to the retained observation.
    Candidate retrieval alone never creates a membership or lights a cell.
    """
    _approved_target(catalog)
    retained = tuple(observations)
    if any(not isinstance(item, Observation) for item in retained):
        raise TypeError("observations must be Observation values")
    if len({item.observation_id for item in retained}) != len(retained):
        raise ValueError("observation IDs must be unique")
    if not isinstance(candidates, Mapping) or not isinstance(eligibility, Mapping):
        raise TypeError("candidates and eligibility must be mappings")
    observation_ids = {item.observation_id for item in retained}
    if set(candidates) - observation_ids or set(eligibility) - observation_ids:
        raise ValueError("candidate or eligibility references an unknown observation")
    if any(not isinstance(value, ApprovedMeaningHit) or key != value.observation_id
           for key, value in candidates.items()):
        raise ValueError("candidate identity differs from its observation key")
    if any(not isinstance(value, VerifiedEvidenceEligibility) or key != value.observation_id
           for key, value in eligibility.items()):
        raise ValueError("eligibility identity differs from its observation key")

    memberships: list[Membership] = []
    unassigned: list[Unassigned] = []
    for observation in retained:
        resolution = observation.hlm_resolution
        hit = candidates.get(observation.observation_id)
        current = eligibility.get(observation.observation_id)
        supported = (
            observation.observation_version == BRIDGE_OBSERVATION_VERSION
            and observation.observation_type == "direct_user"
            and observation.attributed_speaker is None
            and not observation.user_adopted
            and resolution is not None
            and resolution.evidence_id == observation.evidence_id
            and resolution.resolution_id == (
                f"hlm-resolution:{CONTROL_PREFERENCE_RESOLVER_VERSION}:{observation.evidence_id}"
            )
            and resolution.catalog_version == CONTROL_PREFERENCE_CATALOG_VERSION
            and resolution.resolver_version == CONTROL_PREFERENCE_RESOLVER_VERSION
            and resolution.decision == "mapped"
            and resolution.reason_code == "direct_support"
            and resolution.concept_id == CONTROL_PREFERENCE_CONCEPT
            and resolution.candidate_ids == (CONTROL_PREFERENCE_CONCEPT,)
        )
        matching_hit = (
            hit is not None and hit.evidence_id == observation.evidence_id
            and hit.meaning_id == APPROVED_MEANING_ID
            and hit.definition_sha256 == APPROVED_DEFINITION_SHA256
            and hit.map_version == catalog.map_version
            and hit.model_revision == MODEL_REVISION
            and hit.cosine_similarity >= MIN_COSINE_SIMILARITY
            and hit.match_kind == "candidate"
        )
        eligible = (
            current is not None and current.evidence_id == observation.evidence_id
            and current.source_id == observation.source_id
            and current.source_revision == observation.source_revision
            and current.source_message_id == observation.source_message_id
            and current.content_part_id == observation.content_part_id
            and current.evidence_start == observation.evidence_start
            and current.evidence_end == observation.evidence_end
            and current.evidence_sha256_utf8 == observation.evidence_sha256_utf8
            and current.rights_current and current.selection_current
        )
        if supported and matching_hit and eligible:
            memberships.append(Membership(
                observation_id=observation.observation_id,
                slot_id=APPROVED_MEANING_ID,
                map_version=catalog.map_version,
                crosswalk_version=BRIDGE_CROSSWALK_VERSION,
                reason="supported_hlm_with_similarity_candidate",
                weight=1.0,
            ))
        else:
            unassigned.append(Unassigned(observation.observation_id, _reason(observation)))
    validate_memberships(memberships, unassigned=unassigned)
    return CrosswalkProjection(retained, tuple(memberships), tuple(unassigned))
