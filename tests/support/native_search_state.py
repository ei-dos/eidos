"""Arrange a stored snapshot for the existing native evidence-search read tests."""
from types import SimpleNamespace
from eidos.hlm.resolver import resolve_native_catalog_utterance
from eidos.pdm import observation_from_evidence
from eidos.pdm.crosswalk import MAP_VERSION, CROSSWALK_VERSION, OBSERVATION_RULE_VERSION, MUSIC_PREFERENCE_SLOT, CrosswalkProjection
from eidos.pdm.domain import Membership, Unassigned
from eidos.hlm.resolver import MUSIC_PREFERENCE
from eidos.moonphase import utc_bounds_for_local_dates
from eidos.moonphase.aggregate import _aggregate
from eidos.moonphase.domain import GEOMETRY_VERSION, SLOT_COORDINATES
from eidos.storage.evidence import _rehydrate_stored_evidence


def seed_native_search_snapshot(repo, *, tenant_id, request_id, item_order, start_date, end_date, timezone_name):
    stored = repo.get_request_import(tenant_id, request_id, item_order)
    assert stored is not None
    imported = stored["import"]
    assert imported["source_kind"] == "person_provided"
    assert imported["source_id"].startswith("chatgpt-native:")
    messages, spans = _rehydrate_stored_evidence(stored)
    observations = []
    for evidence_id, span in sorted(spans.items()):
        message = messages[span.source_message_id]
        if message.role != "user":
            continue
        resolution = resolve_native_catalog_utterance(evidence_id, message.role, span.text)
        observation = observation_from_evidence(message, span, observation_id=f"pdm-observation:{evidence_id}",
            observation_type="direct_user", observation_version=OBSERVATION_RULE_VERSION,
            source_id=imported["source_id"], source_revision=imported["source_revision"],
            precomputed_resolution=resolution)
        if observation is not None:
            observations.append(observation)
    # Populate the persisted shape consumed by current music-evidence read tests;
    # this is a fixture arrangement, not an alternative product crosswalk.
    memberships = tuple(Membership(obs.observation_id, MUSIC_PREFERENCE_SLOT, MAP_VERSION,
        CROSSWALK_VERSION, "fixture_direct_support", 1.0)
        for obs in observations if obs.hlm_resolution and obs.hlm_resolution.concept_id == MUSIC_PREFERENCE)
    assigned = {m.observation_id for m in memberships}
    projection = CrosswalkProjection(tuple(observations), memberships,
        tuple(Unassigned(obs.observation_id,"unsupported") for obs in observations
              if obs.observation_id not in assigned))
    repo.persist_pdm_projection(tenant_id, imported["import_id"], projection,
        map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION)
    start_utc,end_utc=utc_bounds_for_local_dates(start_date,end_date,timezone_name)
    snapshot=_aggregate(projection.observations,projection.memberships,projection.unassigned,
        selection_version="pdm-selection:m2-fixture:v0.1.0",start_utc=start_utc,end_utc=end_utc,timezone_name=timezone_name,
        map_version=MAP_VERSION,crosswalk_version=CROSSWALK_VERSION,geometry_version=GEOMETRY_VERSION,coordinates=SLOT_COORDINATES)
    saved=repo.persist_moonphase_snapshot(tenant_id,snapshot,[(request_id,item_order)])
    assert repo.get_moonphase_snapshot(tenant_id,saved.stored_snapshot_id,request_id,item_order)==snapshot
    return SimpleNamespace(stored_snapshot_id=saved.stored_snapshot_id,snapshot=snapshot,
        observation_count=len(observations))
