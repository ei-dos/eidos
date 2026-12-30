"""Pure EIDOS-106 axis-core reuse and dated sparse directional calculations.

The caller supplies current authorized observations, accepted memberships and
already stored vectors. Rights, selection generation, vector hashes and cache
persistence belong to the application/storage boundary; this module neither
reads pilot sources nor executes an embedding model.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
import math
from types import MappingProxyType

from eidos.hlm.embedding import EMBEDDING_VERSION, MODEL_REVISION, validated_embedding
from eidos.moonphase.aggregate import _source_instant
from eidos.moonphase.directional import (
    ADDRESS_VERSION, AxisFit, DirectionalBrightness, EvidenceDirection,
    _address_id, directional_brightness, top_three_axis_fit,
)
from eidos.moonphase.period import _canonical_utc
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.catalog_matching import SIMILARITY_CROSSWALK_VERSIONS, SIMILARITY_REASON
from eidos.pdm.domain import Membership, Observation
from eidos.pdm.meaning_catalog import (
    APPROVED_MAP_VERSION, EXPECTED_AXES, load_approved_catalog,
)


AxisVectors = Sequence[tuple[str, Sequence[float]]]
FitAxis = Callable[[str, Sequence[float], str, AxisVectors], AxisFit]
_AXIS_INDEX = {axis_id: index for index, axis_id in enumerate(EXPECTED_AXES)}


@dataclass(frozen=True, slots=True)
class AxisVectorBatch:
    """The twelve complete approved-axis vector sets supplied by a trusted adapter."""

    map_version: str
    model_revision: str
    embedding_version: str
    by_axis: Mapping[str, AxisVectors]

    def __post_init__(self) -> None:
        if (self.map_version != APPROVED_MAP_VERSION
                or self.model_revision != MODEL_REVISION
                or self.embedding_version != EMBEDDING_VERSION
                or not isinstance(self.by_axis, Mapping)
                or set(self.by_axis) != set(EXPECTED_AXES)):
            raise ValueError("axis vectors require the complete approved map and pinned model")
        frozen: dict[str, tuple[tuple[str, tuple[float, ...]], ...]] = {}
        for axis_id in EXPECTED_AXES:
            rows = tuple((meaning_id, tuple(vector))
                         for meaning_id, vector in self.by_axis[axis_id])
            expected = {f"pdm:v0.7-m4/{axis_id}/r{region:02d}/m{slot:03d}"
                        for region in range(1, 10) for slot in range(1, 101)}
            if len(rows) != 900 or {meaning_id for meaning_id, _ in rows} != expected:
                raise ValueError("each axis vector set needs its exact 900 approved meaning IDs")
            frozen[axis_id] = rows
        object.__setattr__(self, "by_axis", MappingProxyType(frozen))


@dataclass(frozen=True, slots=True)
class EvidenceAxisCore:
    evidence_id: str
    map_version: str
    model_revision: str
    embedding_version: str
    fits: tuple[AxisFit, ...]

    def __post_init__(self) -> None:
        if (not isinstance(self.evidence_id, str) or not self.evidence_id.strip()
                or self.map_version != APPROVED_MAP_VERSION
                or self.model_revision != MODEL_REVISION
                or self.embedding_version != EMBEDDING_VERSION
                or len(self.fits) != 12
                or tuple(item.target_axis_id for item in self.fits) != EXPECTED_AXES
                or any(item.evidence_id != self.evidence_id for item in self.fits)):
            raise ValueError("evidence axis core must bind twelve pinned fits to one evidence ID")

    def fit_for(self, axis_id: str) -> AxisFit:
        if axis_id not in _AXIS_INDEX:
            raise ValueError("axis is not approved")
        return self.fits[_AXIS_INDEX[axis_id]]


def build_evidence_axis_cores(
    observations: Iterable[Observation],
    vectors_by_evidence: Mapping[str, Sequence[float]],
    axis_vectors: AxisVectorBatch,
    *,
    fit_axis: FitAxis = top_three_axis_fit,
) -> Mapping[str, EvidenceAxisCore]:
    """Compare each distinct evidence vector to all twelve axes exactly once."""
    retained = tuple(observations)
    if (not isinstance(axis_vectors, AxisVectorBatch)
            or not isinstance(vectors_by_evidence, Mapping)
            or any(not isinstance(item, Observation) for item in retained)
            or len({item.observation_id for item in retained}) != len(retained)):
        raise ValueError("axis core input observations or vector batch are invalid")
    by_evidence: dict[str, Observation] = {}
    for observation in retained:
        previous = by_evidence.setdefault(observation.evidence_id, observation)
        if (previous.source_id != observation.source_id
                or previous.source_revision != observation.source_revision
                or previous.source_message_id != observation.source_message_id
                or previous.source_message_locator != observation.source_message_locator
                or previous.content_part_id != observation.content_part_id
                or previous.evidence_start != observation.evidence_start
                or previous.evidence_end != observation.evidence_end
                or previous.evidence_sha256_utf8 != observation.evidence_sha256_utf8
                or previous.source_time_original != observation.source_time_original
                or previous.source_time_zone != observation.source_time_zone
                or previous.source_time_state != observation.source_time_state
                or previous.source_time_utc != observation.source_time_utc):
            raise ValueError("one evidence ID has conflicting source or time lineage")
    if set(vectors_by_evidence) != set(by_evidence):
        raise ValueError("evidence vectors must exactly cover supplied evidence IDs")
    cores: dict[str, EvidenceAxisCore] = {}
    for evidence_id in sorted(by_evidence):
        vector = validated_embedding(vectors_by_evidence[evidence_id])
        fits = tuple(fit_axis(evidence_id, vector, axis_id, axis_vectors.by_axis[axis_id])
                     for axis_id in EXPECTED_AXES)
        cores[evidence_id] = EvidenceAxisCore(
            evidence_id, axis_vectors.map_version, axis_vectors.model_revision,
            axis_vectors.embedding_version, fits,
        )
    return MappingProxyType(cores)


@dataclass(frozen=True, slots=True)
class CenterSufficientStatistics:
    n: int
    sum_similarity: float
    weighted_axis_sums: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class SparseLight:
    address_id: str
    display_brightness: int

    def __post_init__(self) -> None:
        if (not isinstance(self.address_id, str)
                or not self.address_id.startswith(ADDRESS_VERSION + "|")
                or type(self.display_brightness) is not int
                or not 1 <= self.display_brightness <= 99):
            raise ValueError("sparse lights contain only active versioned 0-99 addresses")


@dataclass(frozen=True, slots=True)
class CenterDirectionalState:
    meaning_id: str
    statistics: CenterSufficientStatistics
    core_values: tuple[float, ...]
    observation_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    unknown_time_observation_ids: tuple[str, ...]
    unknown_time_evidence_ids: tuple[str, ...]
    directional: DirectionalBrightness
    sparse_lights: tuple[SparseLight, ...]


def build_center_directional_states(
    observations: Iterable[Observation],
    memberships: Iterable[Membership],
    axis_cores: Mapping[str, EvidenceAxisCore],
    *,
    start_utc: datetime,
    end_utc: datetime,
) -> tuple[CenterDirectionalState, ...]:
    """Reuse per-evidence cores across approved centers in one dated period.

    Unknown-time memberships retain IDs but never contribute to a dated light.
    This result is a pure input to the later generation-fenced sparse store.
    """
    start = _canonical_utc(start_utc, "start_utc")
    end = _canonical_utc(end_utc, "end_utc")
    if start >= end:
        raise ValueError("directional period must be non-empty")
    retained = tuple(observations)
    links = tuple(memberships)
    if (any(not isinstance(item, Observation) for item in retained)
            or any(not isinstance(item, Membership) for item in links)
            or len({item.observation_id for item in retained}) != len(retained)
            or not isinstance(axis_cores, Mapping)):
        raise ValueError("center observations, memberships or axis cores are invalid")
    by_observation = {item.observation_id: item for item in retained}
    approved = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
    approved_rules = {meaning.production_id: meaning.rule_sha256
                      for meaning in approved.meanings}
    grouped: dict[str, list[tuple[Observation, Membership]]] = {}
    for link in links:
        observation = by_observation.get(link.observation_id)
        if observation is None:
            raise ValueError("membership references an absent observation")
        if (link.map_version != APPROVED_MAP_VERSION
                or link.crosswalk_version not in SIMILARITY_CROSSWALK_VERSIONS
                or link.reason != SIMILARITY_REASON
                or link.weight <= 0
                or link.cosine_similarity is None
                or link.cosine_similarity < 0
                or link.model_revision != MODEL_REVISION
                or link.embedding_version != EMBEDDING_VERSION
                or observation.evidence_id not in axis_cores):
            raise ValueError("center membership requires accepted pinned similarity evidence")
        if link.rule_sha256 != approved_rules.get(link.slot_id):
            raise ValueError("membership must match its approved meaning rule")
        core = axis_cores[observation.evidence_id]
        if (not isinstance(core, EvidenceAxisCore)
                or core.evidence_id != observation.evidence_id
                or core.map_version != link.map_version
                or core.model_revision != link.model_revision
                or core.embedding_version != link.embedding_version):
            raise ValueError("membership and axis core versions or evidence differ")
        grouped.setdefault(link.slot_id, []).append((observation, link))

    states: list[CenterDirectionalState] = []
    for meaning_id, rows in sorted(grouped.items()):
        source_axis = meaning_id.split("/")[1]
        if source_axis not in _AXIS_INDEX:
            raise ValueError("center meaning axis is not approved")
        dated_by_evidence: dict[str, tuple[Observation, Membership]] = {}
        dated_observation_ids: set[str] = set()
        unknown_observation_ids: set[str] = set()
        unknown_evidence_ids: set[str] = set()
        for observation, link in rows:
            if observation.source_time_state == "unknown":
                unknown_observation_ids.add(observation.observation_id)
                unknown_evidence_ids.add(observation.evidence_id)
                continue
            instant = _source_instant(observation)
            if not start <= instant < end:
                continue
            dated_observation_ids.add(observation.observation_id)
            prior = dated_by_evidence.setdefault(observation.evidence_id, (observation, link))
            if prior[1].cosine_similarity != link.cosine_similarity:
                raise ValueError("one center has conflicting duplicate evidence similarity")
        dated = tuple(dated_by_evidence[key] for key in sorted(dated_by_evidence))
        contributions = tuple(EvidenceDirection(observation.evidence_id, link.cosine_similarity)
                              for observation, link in dated)
        positive_fits = tuple(
            axis_cores[observation.evidence_id].fit_for(axis_id)
            for observation, link in dated if link.cosine_similarity > 0
            for axis_id in EXPECTED_AXES if axis_id != source_axis
        )
        directional = directional_brightness(meaning_id, contributions, positive_fits)
        n = len(dated)
        sum_similarity = math.fsum(link.cosine_similarity for _, link in dated)
        sums = tuple((axis_id, math.fsum(
            link.cosine_similarity * axis_cores[observation.evidence_id].fit_for(axis_id).score
            for observation, link in dated
        )) for axis_id in EXPECTED_AXES if axis_id != source_axis)
        statistics = CenterSufficientStatistics(n, sum_similarity, sums)
        weighted_by_axis = dict(sums)
        core_values = tuple(
            directional.center_brightness if axis_id == source_axis
            else (min(1.0, max(0.0, weighted_by_axis[axis_id] / sum_similarity))
                  if sum_similarity > 0 else 0.0)
            for axis_id in EXPECTED_AXES
        )
        sparse: list[SparseLight] = []
        if directional.center_display_brightness > 0:
            sparse.append(SparseLight(_address_id(meaning_id, None, 0),
                                      directional.center_display_brightness))
        sparse.extend(SparseLight(item.address_id, item.display_brightness)
                      for item in directional.peripheral if item.display_brightness > 0)
        states.append(CenterDirectionalState(
            meaning_id=meaning_id, statistics=statistics, core_values=core_values,
            observation_ids=tuple(sorted(dated_observation_ids)),
            evidence_ids=tuple(sorted(dated_by_evidence)),
            unknown_time_observation_ids=tuple(sorted(unknown_observation_ids)),
            unknown_time_evidence_ids=tuple(sorted(unknown_evidence_ids)),
            directional=directional, sparse_lights=tuple(sparse),
        ))
    return tuple(states)
