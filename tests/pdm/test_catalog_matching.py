"""Conservative general catalog matching with synthetic evidence only."""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import pytest

from eidos.hlm.embedding import EMBEDDING_VERSION, MODEL_REVISION
from eidos.hlm.resolver import EvidenceContext, resolve_catalog_statement
from eidos.ingestion.parser import EvidenceSpan, IngestedMessage
from eidos.moonphase.aggregate import aggregate_approved
from eidos.moonphase.display import display_brightness
from eidos.pdm.approved_bridge import ApprovedMeaningHit
from eidos.pdm.catalog_matching import (
    CATALOG_OBSERVATION_VERSION, CATALOG_CROSSWALK_VERSION, project_catalog,
)
from eidos.pdm.domain import observation_from_evidence
from eidos.pdm.meaning_catalog import load_approved_catalog

@pytest.fixture(scope="module")
def catalog():
    return load_approved_catalog(Path(__file__).parents[2] / "docs/ontology/base-meanings")

def _observation(text, key):
    time = "2026-01-06T12:00:00+00:00"
    evidence = EvidenceSpan(f"e-{key}", f"m-{key}", "p", 0, len(text), text,
                            sha256(text.encode()).hexdigest())
    message = IngestedMessage(f"m-{key}", 0, "user", ({"content_part_id":"p","type":"text","text":text},),
                              f"synthetic://m/{key}", time, "UTC", time)
    resolution = resolve_catalog_statement(evidence.evidence_id, text, EvidenceContext(
        speaker="user", observation_type="direct_user", source_time_utc=time))
    return observation_from_evidence(message, evidence, observation_id=f"o-{key}", observation_type="direct_user",
        observation_version=CATALOG_OBSERVATION_VERSION, source_id="synthetic", source_revision="1",
        precomputed_resolution=resolution)

def _hit(obs, meaning, score=.91):
    return ApprovedMeaningHit(obs.observation_id, obs.evidence_id, meaning.production_id,
                              meaning.definition_sha256, meaning.map_version, MODEL_REVISION, score, "candidate")

def test_two_axes_use_one_catalog_and_preserve_raw_provenance(catalog):
    meanings = {item.production_id: item for item in catalog.meanings}
    preference = meanings["pdm:v0.7-m4/preferences/r01/m001"]
    goal = meanings["pdm:v0.7-m4/goals_aspirations/r01/m001"]
    texts = ["저는 강도를 조절할 수 있어서 이 환경이 좋아요.",
             "저는 도움 없이 설명하는 수준에 도달하는 것이 목표예요."]
    observations = tuple(_observation(text, str(i)) for i, text in enumerate(texts))
    results = project_catalog(observations, catalog,
        evidence_texts={o.evidence_id:t for o,t in zip(observations,texts)},
        candidates={observations[0].observation_id:(_hit(observations[0], preference),),
                    observations[1].observation_id:(_hit(observations[1], goal),)})
    assert {m.slot_id for m in results.memberships} == {preference.production_id,goal.production_id}
    for m in results.memberships:
        assert m.weight == 1 and m.cosine_similarity == .91
        assert m.model_revision == MODEL_REVISION and m.embedding_version == EMBEDDING_VERSION
        assert m.rule_sha256 == meanings[m.slot_id].rule_sha256
    snapshot = aggregate_approved(results.observations, results.memberships, results.unassigned,
        selection_version="synthetic", crosswalk_version=CATALOG_CROSSWALK_VERSION,
        start_utc=datetime(2026,1,6,tzinfo=timezone.utc), end_utc=datetime(2026,1,7,tzinfo=timezone.utc))
    assert snapshot.active_cell_count == 2
    assert all(c.brightness == .5 for c in snapshot.cell_states)

@pytest.mark.parametrize("text", [
    "저는 도움 없이 설명하는 수준에 도달하는 것이 목표가 아니에요.",
    "저는 도움 없이 설명하는 수준에 도달하는 것이 목표인지 모르겠어요?",
    "타인은 도움 없이 설명하는 수준에 도달하는 것이 목표예요.",
    "저는 목표가 있어요.",
])
def test_high_similarity_alone_cannot_assign(catalog, text):
    goal = next(m for m in catalog.meanings if m.production_id == "pdm:v0.7-m4/goals_aspirations/r01/m001")
    o = _observation(text,"negative")
    r = project_catalog((o,),catalog,evidence_texts={o.evidence_id:text},candidates={o.observation_id:(_hit(o,goal,1),)})
    assert not r.memberships and r.unassigned

def test_display_cap_keeps_normalization_separate():
    assert [display_brightness(x) for x in (0,.5,.99,1,-.3,float("nan"))] == [0,50,99,99,0,0]


def test_composed_meaning_requires_both_literal_parts_in_context(catalog):
    meaning = next(m for m in catalog.meanings if m.production_id == "pdm:v0.7-m4/preferences/r01/m003")
    assert meaning.target_or_focus and meaning.qualifying_condition
    for text, expected in [
        (f"저는 {meaning.target_or_focus}은 {meaning.qualifying_condition} 좋아해요.", True),
        (f"저는 {meaning.target_or_focus} 좋아해요.", False),
        (f"저는 {meaning.target_or_focus}은 {meaning.qualifying_condition} 안 좋아해요.", False),
    ]:
        o = _observation(text, "composed")
        result = project_catalog((o,),catalog,evidence_texts={o.evidence_id:text},
                                candidates={o.observation_id:(_hit(o,meaning),)})
        assert bool(result.memberships) is expected
