"""Pure, deterministic aggregation for the fixed M2 synthetic fixture."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from datetime import datetime
from hashlib import sha256
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from eidos.hlm.resolver import (
    CONTROL_PREFERENCE_CATALOG_VERSION,
    CONTROL_PREFERENCE_CONCEPT,
    CONTROL_PREFERENCE_RESOLVER_VERSION,
)
from eidos.moonphase.domain import (
    FORMULA_VERSION, SEMANTIC_FORMULA_VERSION,
    CellState,
    Snapshot,
)
from eidos.moonphase.geometry import load_approved_geometry
from eidos.moonphase.period import UTC as UTC
from eidos.moonphase.period import _canonical_utc
from eidos.moonphase.period import (
    utc_bounds_for_local_dates as utc_bounds_for_local_dates,
)
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.approved_bridge import (
    APPROVED_MEANING_ID,
    BRIDGE_CROSSWALK_VERSION,
    BRIDGE_OBSERVATION_VERSION,
)
from eidos.pdm.domain import Membership, Observation, Unassigned, validate_memberships
from eidos.pdm.catalog_matching import CATALOG_CROSSWALK_VERSION, CATALOG_OBSERVATION_VERSION, SEMANTIC_CROSSWALK_VERSION, SEMANTIC_OBSERVATION_VERSION, SEMANTIC_REASON, SIMILARITY_CROSSWALK_VERSIONS, SIMILARITY_REASON, MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION, MULTILINGUAL_OBSERVATION_VERSION
from eidos.hlm.resolver import SEMANTIC_CATALOG_VERSION, SEMANTIC_RESOLVER_VERSION, SEMANTIC_CONCEPT, MULTILINGUAL_CATALOG_VERSION, MULTILINGUAL_RESOLVER_VERSION
from eidos.hlm.embedding import MODEL_REVISION, EMBEDDING_VERSION
from eidos.hlm.resolver import CATALOG_STATEMENT_VERSION, CATALOG_RESOLVER_VERSION, SELF_REPORT_CONCEPT
from eidos.pdm.approved_bridge import MIN_COSINE_SIMILARITY
from eidos.pdm.meaning_catalog import load_approved_catalog


def _source_instant(observation: Observation) -> datetime:
    value = observation.source_time_utc
    if not isinstance(value, str) or not value:
        raise ValueError(f"known source time is missing for {observation.observation_id}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"invalid source_time_utc for {observation.observation_id}") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"source_time_utc must include an offset for {observation.observation_id}")
    return parsed.astimezone(UTC)


def _snapshot_id(
    *,
    selection_version: str,
    start_utc: datetime,
    end_utc: datetime,
    timezone_name: str,
    observations: tuple[Observation, ...],
    memberships: tuple[Membership, ...],
    unassigned: tuple[Unassigned, ...],
    map_version: str,
    geometry_version: str,
    formula_version: str = FORMULA_VERSION,
) -> str:
    manifest = {
        "selection_version": selection_version,
        "start_utc": start_utc.isoformat(),
        "end_utc": end_utc.isoformat(),
        "timezone_name": timezone_name,
        "map_version": map_version,
        "formula_version": formula_version,
        "geometry_version": geometry_version,
        "observations": sorted(
            (
                item.observation_id,
                item.observation_version,
                item.observation_type,
                item.evidence_id,
                item.source_id,
                item.source_revision,
                item.source_message_id,
                item.source_message_locator,
                item.content_part_id,
                item.source_role,
                item.evidence_start,
                item.evidence_end,
                item.evidence_sha256_utf8,
                item.source_time_original,
                item.source_time_zone,
                item.source_time_state,
                item.source_time_utc,
                item.attributed_speaker,
                item.user_adopted,
                item.adoption_context,
            )
            for item in observations
        ),
        "memberships": sorted(
            (
                item.observation_id,
                item.slot_id,
                item.map_version,
                item.crosswalk_version,
                item.reason,
                float(item.weight),
            ) + ((item.cosine_similarity, item.model_revision, item.embedding_version, item.rule_sha256)
                 if item.cosine_similarity is not None else ())
            for item in memberships
        ),
        "unassigned": sorted((item.observation_id, item.reason) for item in unassigned),
    }
    encoded = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return f"moonphase-snapshot:sha256:{sha256(encoded).hexdigest()}"


def _aggregate(
    observations: Iterable[Observation],
    memberships: Iterable[Membership],
    unassigned: Iterable[Unassigned],
    *,
    selection_version: str,
    start_utc: datetime,
    end_utc: datetime,
    timezone_name: str = "UTC",
    map_version: str,
    crosswalk_version: str,
    geometry_version: str,
    coordinates: Mapping[str, tuple[float, float, float]],
    approved: bool = False,
) -> Snapshot:
    """Aggregate selected observations into immutable active CellStates.

    Source times are compared as UTC instants against a half-open interval.
    Unknown-time assigned observations are counted separately and never placed
    in a dated cell. Zero-frequency slots are omitted.
    """
    if not isinstance(selection_version, str) or not selection_version.strip():
        raise ValueError("selection_version must be a non-empty string")
    if not isinstance(timezone_name, str) or not timezone_name.strip():
        raise ValueError("timezone_name must be a non-empty IANA zone name")
    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"unknown IANA timezone: {timezone_name}") from error
    start = _canonical_utc(start_utc, "start_utc")
    end = _canonical_utc(end_utc, "end_utc")
    if start >= end:
        raise ValueError("aggregation interval must be a non-empty half-open interval")

    retained = tuple(observations)
    links = tuple(memberships)
    unassigned_items = tuple(unassigned)
    if any(not isinstance(item, Observation) for item in retained):
        raise TypeError("observations must contain Observation values")
    if any(not isinstance(item, Membership) for item in links):
        raise TypeError("memberships must contain Membership values")
    if any(not isinstance(item, Unassigned) for item in unassigned_items):
        raise TypeError("unassigned must contain Unassigned values")
    observations_by_id = {item.observation_id: item for item in retained}
    if len(observations_by_id) != len(retained):
        raise ValueError("observation IDs must be unique in one snapshot")
    if approved:
        source_spans = {
            (item.source_id, item.source_revision, item.source_message_id,
             item.content_part_id, item.evidence_start, item.evidence_end,
             item.evidence_sha256_utf8)
            for item in retained
        }
        if len(source_spans) != len(retained):
            raise ValueError("approved aggregation requires independent source spans")
    if len({item.observation_id for item in unassigned_items}) != len(unassigned_items):
        raise ValueError("unassigned observation IDs must be unique")
    if set(observations_by_id) != (
        {item.observation_id for item in links}
        | {item.observation_id for item in unassigned_items}
    ):
        raise ValueError("each observation must have membership or an unassigned reason")
    if any(item.observation_id not in observations_by_id for item in links) or any(
        item.observation_id not in observations_by_id for item in unassigned_items
    ):
        raise ValueError("membership and unassigned values must reference supplied observations")
    validate_memberships(links, unassigned=unassigned_items)
    if any(item.map_version != map_version for item in links):
        raise ValueError("membership map_version does not match the selected map")
    if any(item.crosswalk_version != crosswalk_version for item in links):
        raise ValueError("membership crosswalk_version does not match the selected crosswalk")
    if any(item.slot_id not in coordinates for item in links):
        raise ValueError("membership slot is outside the selected geometry")
    if approved:
        for item in links:
            observation = observations_by_id[item.observation_id]
            resolution = observation.hlm_resolution
            if crosswalk_version in {SEMANTIC_CROSSWALK_VERSION, *SIMILARITY_CROSSWALK_VERSIONS}:
                multilingual = crosswalk_version == MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION
                expected_catalog = MULTILINGUAL_CATALOG_VERSION if multilingual else SEMANTIC_CATALOG_VERSION
                expected_resolver = MULTILINGUAL_RESOLVER_VERSION if multilingual else SEMANTIC_RESOLVER_VERSION
                expected_observation = MULTILINGUAL_OBSERVATION_VERSION if multilingual else SEMANTIC_OBSERVATION_VERSION
                if (resolution is None or resolution.decision != "broader"
                        or resolution.catalog_version != expected_catalog
                        or resolution.resolver_version != expected_resolver
                        or resolution.concept_id != SEMANTIC_CONCEPT
                        or resolution.reason_code != "authored_semantic_utterance"
                        or resolution.evidence_id != observation.evidence_id
                        or observation.observation_version != expected_observation
                        or observation.observation_type != "direct_user" or observation.source_role != "user"
                        or observation.attributed_speaker is not None or observation.user_adopted
                        or item.reason != (SIMILARITY_REASON if crosswalk_version in SIMILARITY_CROSSWALK_VERSIONS else SEMANTIC_REASON) or item.weight != 1.0
                        or item.cosine_similarity is None or (round(100*item.cosine_similarity)<=0 if crosswalk_version in SIMILARITY_CROSSWALK_VERSIONS else item.cosine_similarity < MIN_COSINE_SIMILARITY)
                        or item.model_revision != MODEL_REVISION or item.embedding_version != EMBEDDING_VERSION):
                    raise ValueError("semantic aggregation requires supported authored evidence")
                continue
            if crosswalk_version == CATALOG_CROSSWALK_VERSION:
                control_supported = (resolution is not None
                    and resolution.decision == "mapped"
                    and resolution.concept_id == CONTROL_PREFERENCE_CONCEPT
                    and resolution.catalog_version == CONTROL_PREFERENCE_CATALOG_VERSION
                    and resolution.resolver_version == CONTROL_PREFERENCE_RESOLVER_VERSION
                    and resolution.reason_code == "direct_support"
                    and resolution.candidate_ids == (CONTROL_PREFERENCE_CONCEPT,)
                    and item.slot_id == APPROVED_MEANING_ID)
                literal_supported = (resolution is not None
                    and resolution.decision == "broader"
                    and resolution.concept_id == SELF_REPORT_CONCEPT
                    and resolution.catalog_version == CATALOG_STATEMENT_VERSION
                    and resolution.resolver_version == CATALOG_RESOLVER_VERSION
                    and resolution.reason_code == "explicit_self_report"
                    and resolution.candidate_ids == (SELF_REPORT_CONCEPT,))
                if (not (control_supported or literal_supported)
                        or observation.observation_version != CATALOG_OBSERVATION_VERSION
                        or observation.observation_type != "direct_user"
                        or observation.source_role != "user"
                        or observation.attributed_speaker is not None or observation.user_adopted
                        or resolution is None or resolution.evidence_id != observation.evidence_id
                        or resolution.resolution_id != f"hlm-resolution:{resolution.resolver_version}:{observation.evidence_id}"
                        or item.reason != "supported_hlm_with_similarity_candidate"
                        or item.weight != 1.0 or item.cosine_similarity is None
                        or item.cosine_similarity < MIN_COSINE_SIMILARITY
                        or item.model_revision != MODEL_REVISION or item.embedding_version != EMBEDDING_VERSION):
                    raise ValueError("catalog aggregation requires supported versioned memberships")
                continue
            if (
                item.slot_id != APPROVED_MEANING_ID
                or item.reason != "supported_hlm_with_similarity_candidate"
                or item.weight != 1.0
                or observation.observation_version != BRIDGE_OBSERVATION_VERSION
                or observation.observation_type != "direct_user"
                or observation.attributed_speaker is not None
                or observation.user_adopted
                or resolution is None
                or resolution.evidence_id != observation.evidence_id
                or resolution.resolution_id != (
                    f"hlm-resolution:{CONTROL_PREFERENCE_RESOLVER_VERSION}:{observation.evidence_id}"
                )
                or resolution.catalog_version != CONTROL_PREFERENCE_CATALOG_VERSION
                or resolution.resolver_version != CONTROL_PREFERENCE_RESOLVER_VERSION
                or resolution.decision != "mapped"
                or resolution.reason_code != "direct_support"
                or resolution.concept_id != CONTROL_PREFERENCE_CONCEPT
                or resolution.candidate_ids != (CONTROL_PREFERENCE_CONCEPT,)
            ):
                raise ValueError("approved aggregation accepts only supported bridge memberships")

    unknown_observation_ids = {
        item.observation_id
        for item in links
        if observations_by_id[item.observation_id].source_time_state == "unknown" and item.weight > 0
    }
    formula_version = SEMANTIC_FORMULA_VERSION if crosswalk_version in {SEMANTIC_CROSSWALK_VERSION,*SIMILARITY_CROSSWALK_VERSIONS} else FORMULA_VERSION
    cosine_by_observation = {(link.slot_id,link.observation_id):link.cosine_similarity for link in links}
    frequencies: dict[str, list[tuple[str, float]]] = {}
    for membership in links:
        if membership.weight <= 0:
            continue
        observation = observations_by_id[membership.observation_id]
        if observation.source_time_state == "unknown":
            continue
        instant = _source_instant(observation)
        if start <= instant < end:
            frequencies.setdefault(membership.slot_id, []).append(
                (membership.observation_id, float(membership.weight))
            )

    normalized_unassigned = tuple(sorted(unassigned_items, key=lambda item: item.observation_id))
    rule_versions = tuple(sorted({item.observation_version for item in retained}))
    normalized_memberships = tuple(sorted(links, key=lambda item: (item.observation_id, item.slot_id)))
    crosswalk_versions = {item.crosswalk_version for item in normalized_memberships}
    if len(crosswalk_versions) > 1:
        raise ValueError("one snapshot cannot combine crosswalk versions")
    snapshot_id = _snapshot_id(
        selection_version=selection_version,
        start_utc=start,
        end_utc=end,
        timezone_name=timezone_name,
        observations=retained,
        memberships=normalized_memberships,
        unassigned=normalized_unassigned,
        map_version=map_version,
        geometry_version=geometry_version, formula_version=formula_version,
    )
    cells: list[CellState] = []
    for slot_id, contributions in sorted(frequencies.items()):
        frequency = math.fsum(weight for _, weight in contributions)
        if frequency <= 0:
            continue
        observation_ids = tuple(sorted({observation_id for observation_id, _ in contributions}))
        cells.append(
            CellState(
                slot_id=slot_id,
                coordinates=coordinates[slot_id],
                frequency=frequency,
                brightness=(round(min(.99, math.fsum(cosine_by_observation[(slot_id,oid)] for oid in observation_ids)/len(observation_ids)),4)
                            if crosswalk_version in {SEMANTIC_CROSSWALK_VERSION,*SIMILARITY_CROSSWALK_VERSIONS} else round(frequency / (frequency + 1.0), 4)),
                observation_count=len(observation_ids),
                observation_ids=observation_ids,
                selection_version=selection_version,
                snapshot_id=snapshot_id,
                map_version=map_version,
                crosswalk_version=crosswalk_version,
                formula_version=formula_version,
                geometry_version=geometry_version,
                evidence_ids=(tuple(sorted(observations_by_id[observation_id].evidence_id
                                           for observation_id in observation_ids)) if approved else ()),
            )
        )
    return Snapshot(
        snapshot_id=snapshot_id,
        selection_version=selection_version,
        map_version=map_version,
        crosswalk_version=crosswalk_version,
        formula_version=formula_version,
        geometry_version=geometry_version,
        start_utc=start,
        end_utc=end,
        timezone_name=timezone_name,
        observation_rule_versions=rule_versions,
        cell_states=tuple(cells),
        unassigned=normalized_unassigned,
        unknown_time_observation_count=len(unknown_observation_ids),
    )




def aggregate_approved(
    observations: Iterable[Observation],
    memberships: Iterable[Membership],
    unassigned: Iterable[Unassigned],
    *,
    selection_version: str,
    start_utc: datetime,
    end_utc: datetime,
    timezone_name: str = "UTC",
    crosswalk_version: str = BRIDGE_CROSSWALK_VERSION,
) -> Snapshot:
    """Aggregate approved memberships on the pinned catalog geometry.

    Current rights and selection must have been checked by the upstream bridge.
    Unaccepted candidates never contribute. Accepted resemblance memberships
    count with unit frequency and use mean raw cosine for brightness, capped
    at .99; historical versions retain their original frequency formula.
    """
    catalog = load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
    geometry = load_approved_geometry(catalog)
    if crosswalk_version in {CATALOG_CROSSWALK_VERSION, SEMANTIC_CROSSWALK_VERSION, *SIMILARITY_CROSSWALK_VERSIONS}:
        coordinates = {slot.production_id: slot.coordinates for slot in geometry.slots}
        rules = {meaning.production_id: meaning.rule_sha256 for meaning in catalog.meanings}
        memberships = tuple(memberships)
        if any(item.rule_sha256 != rules.get(item.slot_id) for item in memberships):
            raise ValueError("catalog membership rule differs from approved meaning")
    elif crosswalk_version == BRIDGE_CROSSWALK_VERSION:
        target = next((slot for slot in geometry.slots if slot.production_id == APPROVED_MEANING_ID), None)
        if target is None:
            raise ValueError("approved bridge target is missing from frozen geometry")
        coordinates = {APPROVED_MEANING_ID: target.coordinates}
    else:
        raise ValueError("unknown approved crosswalk")
    return _aggregate(
        observations, memberships, unassigned,
        selection_version=selection_version, start_utc=start_utc, end_utc=end_utc,
        timezone_name=timezone_name, map_version=catalog.map_version,
        crosswalk_version=crosswalk_version,
        geometry_version=geometry.geometry_version,
        coordinates=coordinates, approved=True,
    )
