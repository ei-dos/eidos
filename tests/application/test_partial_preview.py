from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from eidos.application import partial_preview
from eidos.hlm.embedding import EMBEDDING_VERSION, MODEL_REVISION
from eidos.hlm.models import HLMResolution
from eidos.hlm.resolver import MULTILINGUAL_CATALOG_VERSION, MULTILINGUAL_RESOLVER_VERSION, SEMANTIC_CONCEPT
from eidos.paths import ONTOLOGY_CATALOG_ROOT
from eidos.pdm.catalog_matching import MULTILINGUAL_OBSERVATION_VERSION, MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION, SIMILARITY_REASON
from eidos.pdm.domain import Membership, Observation
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION, load_approved_catalog


def _fixture():
    ids = (str(uuid4()), str(uuid4()))
    requests = {
        f"request-{index}": {
            "request": {"status": "completed"},
            "items": [{
                "item_order": 0, "item_status": "accepted", "import_id": UUID(import_id),
                "source_id": f"synthetic-source-{index}", "source_revision": "v1",
                "source_sha256": "a" * 64, "source_locator": f"approved-{index}.json#/0",
            }],
        }
        for index, import_id in enumerate(ids)
    }
    job = SimpleNamespace(state="completed", checkpoint={
        "phase": "completed", "item_request_ids": list(requests),
        "items_total": 2, "items_completed": 2,
        "completed_item_orders": [0, 1], "accepted_items": 2, "quarantined_items": 0,
    })

    class Repository:
        generation = 7
        projection_reads = []

        def get_active_import_selection(self, _tenant):
            return SimpleNamespace(generation=self.generation, aliases=(("prior", 0, uuid4()),))

        def get_request(self, _tenant, request_id):
            return requests[request_id]

        def get_pdm_projection(self, _tenant, import_id, **_kwargs):
            self.projection_reads.append(import_id)
            if str(import_id) != ids[0]:
                return None
            return SimpleNamespace(
                observations=(SimpleNamespace(source_time_utc="2026-01-01T00:00:00Z"),),
                memberships=(), unassigned=(),
            )

    return job, Repository(), ids


def test_preview_reads_only_committed_current_projections_and_keeps_final_selection(monkeypatch):
    job, repository, ids = _fixture()
    snapshot = object()
    monkeypatch.setattr(partial_preview, "is_authorized_native_source", lambda *_: True)
    monkeypatch.setattr(partial_preview, "aggregate_approved", lambda *_, **__: snapshot)
    result = partial_preview.committed_partial_preview(
        repository, tenant_id="synthetic-tenant", job=job,
        rights_manifest_bytes=b"synthetic", owner_local_rights_provider=None,
    )
    assert result == (snapshot, 1, 2, 7)
    assert [str(value) for value in repository.projection_reads] == list(ids)
    assert repository.generation == 7


def test_preview_fails_closed_on_rights_or_generation_change(monkeypatch):
    job, repository, _ids = _fixture()
    monkeypatch.setattr(partial_preview, "is_authorized_native_source", lambda *_: False)
    with pytest.raises(LookupError, match="unavailable"):
        partial_preview.committed_partial_preview(
            repository, tenant_id="synthetic-tenant", job=job,
            rights_manifest_bytes=None, owner_local_rights_provider=None,
        )
    monkeypatch.setattr(partial_preview, "is_authorized_native_source", lambda *_: True)
    def changed_generation(*_args, **_kwargs):
        repository.generation = 8
        return SimpleNamespace(observations=(SimpleNamespace(source_time_utc="2026-01-01T00:00:00Z"),),
                               memberships=(), unassigned=())
    repository.get_pdm_projection = changed_generation
    with pytest.raises(LookupError, match="unavailable"):
        partial_preview.committed_partial_preview(
            repository, tenant_id="synthetic-tenant", job=job,
            rights_manifest_bytes=b"synthetic", owner_local_rights_provider=None,
        )


def test_preview_aggregates_only_persisted_approved_cells_without_publication(monkeypatch):
    job, repository, ids = _fixture()
    meaning = load_approved_catalog(ONTOLOGY_CATALOG_ROOT).meanings[0]
    resolution = HLMResolution(
        "synthetic-resolution", "synthetic-evidence", MULTILINGUAL_CATALOG_VERSION,
        MULTILINGUAL_RESOLVER_VERSION, "broader", SEMANTIC_CONCEPT,
        (SEMANTIC_CONCEPT,), "authored_semantic_utterance",
    )
    observation = Observation(
        observation_id="synthetic-observation", observation_version=MULTILINGUAL_OBSERVATION_VERSION,
        observation_type="direct_user", evidence_id="synthetic-evidence",
        source_id="synthetic-source", source_revision="v1",
        source_message_id="synthetic-message", source_message_locator="synthetic.json#/0",
        content_part_id="synthetic-part", source_role="user", evidence_start=0,
        evidence_end=1, evidence_sha256_utf8="a" * 64,
        source_time_original="2026-01-01T00:00:00Z", source_time_zone="UTC",
        source_time_utc="2026-01-01T00:00:00Z", source_time_state="known",
        hlm_resolution=resolution,
    )
    membership = Membership(
        observation.observation_id, meaning.production_id, APPROVED_MAP_VERSION,
        MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION, SIMILARITY_REASON, 1.0, 0.9,
        MODEL_REVISION, EMBEDDING_VERSION, meaning.rule_sha256,
    )
    repository.get_pdm_projection = lambda _tenant, import_id, **_kwargs: (
        SimpleNamespace(observations=(observation,), memberships=(membership,), unassigned=())
        if str(import_id) == ids[0] else None
    )
    monkeypatch.setattr(partial_preview, "is_authorized_native_source", lambda *_: True)
    snapshot, projected, accepted, generation = partial_preview.committed_partial_preview(
        repository, tenant_id="synthetic-tenant", job=job,
        rights_manifest_bytes=b"synthetic", owner_local_rights_provider=None,
    )
    assert (projected, accepted, generation) == (1, 2, 7)
    assert snapshot.active_cell_count == 1
    assert snapshot.cell_states[0].slot_id == meaning.production_id


def test_preview_ends_when_all_job_aliases_are_published(monkeypatch):
    job, repository, ids = _fixture()
    repository.get_active_import_selection = lambda _tenant: SimpleNamespace(
        generation=8,
        aliases=tuple((f"request-{index}", 0, UUID(import_id))
                      for index, import_id in enumerate(ids)),
    )
    monkeypatch.setattr(partial_preview, "is_authorized_native_source", lambda *_: True)
    assert partial_preview.committed_partial_preview(
        repository, tenant_id="synthetic-tenant", job=job,
        rights_manifest_bytes=b"synthetic", owner_local_rights_provider=None,
    ) is None
    assert repository.projection_reads == []
