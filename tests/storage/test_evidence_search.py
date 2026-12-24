from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from eidos.hlm import resolve_fixture_candidate
from eidos.ingestion import parse_document
from eidos.pdm import observation_from_evidence
from eidos.pdm.crosswalk import (
    CROSSWALK_VERSION,
    MAP_VERSION,
    OBSERVATION_RULE_VERSION,
    project_fixture_crosswalk,
)
from eidos.storage.repository import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/environment"))
from db_guard import read_env_file, validate_config  # noqa: E402

_TENANTS: set[str] = set()
_SOURCE_ID = "synthetic:canonical-conversation"
_SOURCE_REVISION = "1"
_SOURCE_SHA256 = "cf931440ba044d7246b10a726f3fbad6ec98e092528e50f1ee5f4eb372242cc2"
_SLOT = "pdm:slot:fixture:preferences:music"


@pytest.fixture(scope="session")
def engine():
    values = read_env_file(ROOT / ".env")
    validate_config(values)
    url = os.environ.get("DATABASE_URL", values["EIDOS_DATABASE_URL"])
    validate_config({**values, "EIDOS_DATABASE_URL": url})
    created = create_engine(url, pool_pre_ping=True)
    yield created
    created.dispose()


@pytest.fixture
def repo(engine):
    repository = PostgresRepository(engine)
    yield repository
    for tenant in tuple(_TENANTS):
        with engine.begin() as connection:
            connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
            for table in (
                "eidos_import_request_items", "eidos_import_requests", "eidos_pdm_memberships",
                "eidos_pdm_unassigned", "eidos_pdm_import_observation_refs", "eidos_pdm_observations",
                "eidos_imports", "eidos_source_identity_fences",
            ):
                connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant})
    _TENANTS.clear()


def _seed(repo: PostgresRepository) -> tuple[str, str]:
    tenant, request_id = f"evidence-search-{uuid4()}", f"evidence-request-{uuid4()}"
    _TENANTS.add(tenant)
    payload = (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()
    conversation = parse_document(payload)
    repo.prepare_request(tenant, request_id, [payload])
    assert repo.process_request(tenant, request_id, [payload]).status == "completed"
    stored = repo.get_request_import(tenant, request_id, 0)
    assert stored is not None
    messages = {message.source_message_id: message for message in conversation.messages}
    observations = tuple(
        observation for span in conversation.evidence_spans
        if (observation := observation_from_evidence(
            messages[span.source_message_id], span,
            resolver=resolve_fixture_candidate, observation_id=f"pdm-observation:{span.evidence_id}", observation_type="direct_user",
            observation_version=OBSERVATION_RULE_VERSION, source_id=conversation.provenance.source_id,
            source_revision=conversation.provenance.source_revision,
        )) is not None
    )
    projection = project_fixture_crosswalk(observations)
    repo.persist_pdm_projection(
        tenant, stored["import"]["import_id"], projection,
        map_version=MAP_VERSION, crosswalk_version=CROSSWALK_VERSION,
    )
    repo.set_active_import_selection(tenant, [(request_id, 0)])
    return tenant, request_id


def _search(repo: PostgresRepository, tenant: str, request_id: str, **kwargs):
    identity = {"source_id": _SOURCE_ID, "source_revision": _SOURCE_REVISION, "source_sha256": _SOURCE_SHA256}
    identity.update(kwargs)
    return repo.search_music_preference_evidence(tenant, request_id, 0, **identity)


def test_unbounded_search_returns_exact_direct_user_matches_unknown_time_and_replays(repo):
    tenant, request_id = _seed(repo)
    payload = (ROOT / "tests/fixtures/m1_synthetic.json").read_bytes()
    replay_request = f"evidence-replay-{uuid4()}"
    repo.prepare_request(tenant, replay_request, [payload])
    assert repo.process_request(tenant, replay_request, [payload]).status == "completed"
    repo.set_active_import_selection(tenant, [(request_id, 0), (replay_request, 0)])
    result = _search(repo, tenant, request_id)
    replay = _search(repo, tenant, replay_request)

    assert result is not None and result.decision == "supported"
    assert result.claim == "사용자는 음악을 좋아한다고 말했습니다."
    assert [row["evidence_id"] for row in result.evidence] == ["E1", "E3"]
    assert [row["evidence_id"] for row in result.unknown_time_evidence] == ["E5"]
    assert [
        (row["source_message_id"], row["content_part_id"], row["start_offset"], row["end_offset"], row["text_sha256"])
        for row in (*result.evidence, *result.unknown_time_evidence)
    ] == [
        ("M1", "M1-P1", 0, 8, "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"),
        ("M2", "M2-P1", 0, 8, "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"),
        ("M4", "M4-P1", 0, 8, "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"),
    ]
    assert all(
        row["source_role"] == "user" and row["exact_text"] == "음악을 좋아해."
        for row in (*result.evidence, *result.unknown_time_evidence)
    )
    assert replay == result
    assert repo.delete_request(tenant, request_id)
    remaining = _search(repo, tenant, replay_request)
    assert remaining is not None and remaining.evidence == result.evidence
    assert remaining.result_id != result.result_id


def test_utc_half_open_filter_excludes_unknown_as_match_but_retains_it_separately(repo):
    tenant, request_id = _seed(repo)
    jan_first = _search(repo, tenant, request_id,
        start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc))
    jan_second = _search(repo, tenant, request_id,
        start_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 3, tzinfo=timezone.utc))
    no_dated_match = _search(repo, tenant, request_id,
        start_utc=datetime(2026, 1, 3, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 4, tzinfo=timezone.utc))

    assert jan_first is not None and [row["evidence_id"] for row in jan_first.evidence] == ["E1"]
    assert [row["evidence_id"] for row in jan_first.unknown_time_evidence] == ["E5"]
    assert jan_second is not None and [row["evidence_id"] for row in jan_second.evidence] == ["E3"]
    assert no_dated_match is not None and no_dated_match.decision == "abstain"
    assert no_dated_match.reason == "unknown_time_only" and no_dated_match.evidence == ()
    assert [row["evidence_id"] for row in no_dated_match.unknown_time_evidence] == ["E5"]


def test_unknown_only_supports_undated_query_but_not_dated_query(repo, engine):
    tenant, request_id = _seed(repo)
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
        connection.execute(text(
            "DELETE FROM eidos_pdm_memberships WHERE tenant_id=:tenant AND slot_id=:slot "
            "AND observation_row_id IN (SELECT observation_row_id FROM eidos_pdm_import_observation_refs "
            "WHERE tenant_id=:tenant AND import_id IN (SELECT import_id FROM eidos_import_request_items "
            "WHERE tenant_id=:tenant AND request_id=:request) AND evidence_id IN ('E1','E3'))"
        ), {"tenant": tenant, "slot": _SLOT, "request": request_id})
    undated = _search(repo, tenant, request_id)
    dated = _search(repo, tenant, request_id,
        start_utc=datetime(2026, 1, 3, tzinfo=timezone.utc),
        end_utc=datetime(2026, 1, 4, tzinfo=timezone.utc))
    assert undated is not None and undated.decision == "supported"
    assert undated.evidence == () and [row["evidence_id"] for row in undated.unknown_time_evidence] == ["E5"]
    assert dated is not None and dated.decision == "abstain" and dated.reason == "unknown_time_only"


def test_unsupported_filter_cross_tenant_and_deleted_source_fail_closed(repo):
    tenant, request_id = _seed(repo)
    other = _search(repo, f"other-{uuid4()}", request_id)
    unsupported = _search(repo, tenant, request_id, slot_id="pdm:slot:unsupported")
    assert other is None
    assert unsupported is not None and unsupported.decision == "abstain" and unsupported.reason == "unsupported"
    assert repo.delete_source(tenant, _SOURCE_ID, _SOURCE_REVISION)
    assert _search(repo, tenant, request_id) is None


def test_ambiguous_candidate_abstains_when_no_music_membership_exists(repo, engine):
    tenant, request_id = _seed(repo)
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
        connection.execute(text(
            "DELETE FROM eidos_pdm_memberships WHERE tenant_id=:tenant AND slot_id=:slot"
        ), {"tenant": tenant, "slot": _SLOT})
    result = _search(repo, tenant, request_id)
    assert result is not None and result.decision == "abstain" and result.reason == "ambiguous"
    assert result.evidence == () and result.unknown_time_evidence == ()


def test_ineligible_unassigned_evidence_cannot_create_ambiguous_abstention(repo, engine):
    tenant, request_id = _seed(repo)
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
        connection.execute(text(
            "DELETE FROM eidos_pdm_memberships WHERE tenant_id=:tenant AND slot_id=:slot"
        ), {"tenant": tenant, "slot": _SLOT})
        connection.execute(text(
            "UPDATE eidos_pdm_observations o SET attributed_speaker='third_party' "
            "FROM eidos_pdm_import_observation_refs ref "
            "WHERE ref.tenant_id=:tenant AND ref.import_id IN (SELECT import_id FROM eidos_import_request_items "
            "WHERE tenant_id=:tenant AND request_id=:request) AND ref.evidence_id='E4' "
            "AND o.tenant_id=ref.tenant_id AND o.observation_row_id=ref.observation_row_id"
        ), {"tenant": tenant, "request": request_id})
    result = _search(repo, tenant, request_id)
    assert result is not None and result.decision == "abstain" and result.reason == "insufficient"


def test_no_candidate_returns_insufficient_abstention(repo, engine):
    tenant, request_id = _seed(repo)
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
        connection.execute(text(
            "DELETE FROM eidos_pdm_import_observation_refs WHERE tenant_id=:tenant "
            "AND import_id IN (SELECT import_id FROM eidos_import_request_items WHERE tenant_id=:tenant AND request_id=:request)"
        ), {"tenant": tenant, "request": request_id})
    result = _search(repo, tenant, request_id)
    assert result is not None and result.decision == "abstain" and result.reason == "insufficient"


def test_noncanonical_import_kind_or_digest_never_inherits_fixture_mapping(repo, engine):
    tenant, request_id = _seed(repo)
    assert _search(repo, tenant, request_id, source_sha256="0" * 64) is None
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id', :tenant, true)"), {"tenant": tenant})
        connection.execute(text(
            "UPDATE eidos_imports SET source_kind='other_synthetic' "
            "WHERE tenant_id=:tenant AND source_id=:source AND source_revision=:revision"
        ), {"tenant": tenant, "source": _SOURCE_ID, "revision": _SOURCE_REVISION})
    assert _search(repo, tenant, request_id) is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"start_utc": datetime(2026, 1, 1, tzinfo=timezone.utc)},
        {"start_utc": datetime(2026, 1, 1), "end_utc": datetime(2026, 1, 2, tzinfo=timezone.utc)},
        {"start_utc": datetime(2026, 1, 2, tzinfo=timezone.utc), "end_utc": datetime(2026, 1, 1, tzinfo=timezone.utc)},
    ],
)
def test_invalid_time_bounds_are_rejected(repo, kwargs):
    tenant, request_id = _seed(repo)
    with pytest.raises(ValueError):
        _search(repo, tenant, request_id, **kwargs)
