"""Pure, deterministic aggregation for the fixed M2 synthetic fixture."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from eidos.pdm.crosswalk import (
    ALTERNATE_CROSSWALK_VERSION, ALTERNATE_MAP_VERSION, CROSSWALK_VERSION, MAP_VERSION,
    FixtureMode,
)
from eidos.pdm.domain import Membership, Observation, Unassigned, validate_memberships
from eidos.pdm.approved_bridge import (
    APPROVED_MEANING_ID, BRIDGE_CROSSWALK_VERSION, BRIDGE_OBSERVATION_VERSION,
)
from eidos.hlm.resolver import (
    CONTROL_PREFERENCE_CATALOG_VERSION, CONTROL_PREFERENCE_CONCEPT,
    CONTROL_PREFERENCE_RESOLVER_VERSION,
)
from eidos.pdm.meaning_catalog import load_approved_catalog
from eidos.moonphase.geometry import load_approved_geometry

from eidos.moonphase.domain import (
    FORMULA_VERSION,
    GEOMETRY_VERSION,
    ALTERNATE_GEOMETRY_VERSION,
    ALTERNATE_SLOT_COORDINATES,
    SLOT_COORDINATES,
    CellState,
    Snapshot,
)


UTC = timezone.utc


def _canonical_utc(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be a timezone-aware datetime")
    normalized = value.astimezone(UTC)
    if value.utcoffset() != timedelta(0):
        raise ValueError(f"{label} must be supplied in UTC")
    return normalized


def _local_midnight_utc(day: date, zone: ZoneInfo) -> datetime:
    local = datetime.combine(day, time.min)
    candidates: list[datetime] = []
    for fold in (0, 1):
        aware = local.replace(tzinfo=zone, fold=fold)
        round_trip = aware.astimezone(UTC).astimezone(zone)
        if round_trip.replace(tzinfo=None) == local:
            candidates.append(aware.astimezone(UTC))
    distinct = set(candidates)
    if not distinct:
        raise ValueError(f"local midnight does not exist in {zone.key} on {day.isoformat()}")
    if len(distinct) > 1:
        raise ValueError(f"local midnight is ambiguous in {zone.key} on {day.isoformat()}")
    return next(iter(distinct))


def utc_bounds_for_local_dates(
    start_date: date, end_date: date, timezone_name: str
) -> tuple[datetime, datetime]:
    """Convert inclusive local calendar dates to UTC half-open bounds.

    Ambiguous or nonexistent local midnight boundaries are rejected instead of
    silently choosing a fold or inventing an offset.
    """
    if not isinstance(start_date, date) or isinstance(start_date, datetime):
        raise TypeError("start_date must be a date")
    if not isinstance(end_date, date) or isinstance(end_date, datetime):
        raise TypeError("end_date must be a date")
    if start_date > end_date:
        raise ValueError("start_date must not be after end_date")
    if not isinstance(timezone_name, str) or not timezone_name:
        raise ValueError("timezone_name must be a non-empty IANA zone name")
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"unknown IANA timezone: {timezone_name}") from error
    try:
        exclusive_end_date = end_date + timedelta(days=1)
    except OverflowError as error:
        raise ValueError("end_date cannot be advanced to an exclusive boundary") from error
    start = _local_midnight_utc(start_date, zone)
    end = _local_midnight_utc(exclusive_end_date, zone)
    if start >= end:
        raise ValueError("local date selection must produce a non-empty UTC interval")
    return start, end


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
) -> str:
    manifest = {
        "selection_version": selection_version,
        "start_utc": start_utc.isoformat(),
        "end_utc": end_utc.isoformat(),
        "timezone_name": timezone_name,
        "map_version": map_version,
        "formula_version": FORMULA_VERSION,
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
            )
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
        geometry_version=geometry_version,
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
                brightness=round(frequency / (frequency + 1.0), 4),
                observation_count=len(observation_ids),
                observation_ids=observation_ids,
                selection_version=selection_version,
                snapshot_id=snapshot_id,
                map_version=map_version,
                crosswalk_version=crosswalk_version,
                formula_version=FORMULA_VERSION,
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
        formula_version=FORMULA_VERSION,
        geometry_version=geometry_version,
        start_utc=start,
        end_utc=end,
        timezone_name=timezone_name,
        observation_rule_versions=rule_versions,
        cell_states=tuple(cells),
        unassigned=normalized_unassigned,
        unknown_time_observation_count=len(unknown_observation_ids),
    )


def aggregate_fixture(
    observations: Iterable[Observation],
    memberships: Iterable[Membership],
    unassigned: Iterable[Unassigned],
    *,
    selection_version: str,
    start_utc: datetime,
    end_utc: datetime,
    timezone_name: str = "UTC",
    fixture_mode: FixtureMode = "v0.1.0",
) -> Snapshot:
    """Preserve the M2 fixture aggregation contract and snapshots."""
    if fixture_mode not in ("v0.1.0", "v0.2.0"):
        raise ValueError("unsupported fixture_mode")
    alternate = fixture_mode == "v0.2.0"
    return _aggregate(
        observations, memberships, unassigned,
        selection_version=selection_version, start_utc=start_utc, end_utc=end_utc,
        timezone_name=timezone_name,
        map_version=ALTERNATE_MAP_VERSION if alternate else MAP_VERSION,
        crosswalk_version=ALTERNATE_CROSSWALK_VERSION if alternate else CROSSWALK_VERSION,
        geometry_version=ALTERNATE_GEOMETRY_VERSION if alternate else GEOMETRY_VERSION,
        coordinates=ALTERNATE_SLOT_COORDINATES if alternate else SLOT_COORDINATES,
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
) -> Snapshot:
    """Aggregate a bridge-approved meaning on the pinned M4/M5 catalog geometry.

    Current rights and selection must have been checked by the upstream bridge.
    Candidate similarity never contributes to period frequency or brightness.
    """
    catalog = load_approved_catalog(Path(__file__).resolve().parents[3]
                                    / "docs/ontology/base-meanings")
    geometry = load_approved_geometry(catalog)
    target = next((slot for slot in geometry.slots
                   if slot.production_id == APPROVED_MEANING_ID), None)
    if target is None:
        raise ValueError("approved bridge target is missing from frozen geometry")
    return _aggregate(
        observations, memberships, unassigned,
        selection_version=selection_version, start_utc=start_utc, end_utc=end_utc,
        timezone_name=timezone_name, map_version=catalog.map_version,
        crosswalk_version=BRIDGE_CROSSWALK_VERSION,
        geometry_version=geometry.geometry_version,
        coordinates={APPROVED_MEANING_ID: target.coordinates}, approved=True,
    )
