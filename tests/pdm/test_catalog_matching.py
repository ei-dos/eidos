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


def test_semantic_user_text_without_literal_self_prefix_and_similarity_brightness(catalog):
    from eidos.hlm.resolver import resolve_semantic_statement
    from eidos.pdm.catalog_matching import SEMANTIC_OBSERVATION_VERSION, SEMANTIC_CROSSWALK_VERSION, SemanticComponentSupport, project_semantic_catalog
    from dataclasses import replace
    text="쉽고 명확하게 말하는 표현이 좋아요."
    old=_observation(text,"semantic")
    obs=replace(old, observation_version=SEMANTIC_OBSERVATION_VERSION,
                hlm_resolution=resolve_semantic_statement(old.evidence_id,text,EvidenceContext(speaker="user",observation_type="direct_user",source_time_utc=old.source_time_utc)))
    meaning=next(m for m in catalog.meanings if m.production_id=="pdm:v0.7-m4/aesthetics_expression/r01/m001")
    vec=(1.0,)+(0.0,)*1023
    class Fixed:
        def embed_many(self,texts): return tuple(vec for _ in texts)
    result=project_semantic_catalog((obs,),catalog,evidence_texts={obs.evidence_id:text},candidates={obs.observation_id:(_hit(obs,meaning,.83),)},evidence_vectors={obs.observation_id:vec},component_support=SemanticComponentSupport(Fixed()))
    assert len(result.memberships)==1 and result.memberships[0].cosine_similarity==.83
    snapshot=aggregate_approved(result.observations,result.memberships,result.unassigned,selection_version="semantic",crosswalk_version=SEMANTIC_CROSSWALK_VERSION,start_utc=datetime(2026,1,6,tzinfo=timezone.utc),end_utc=datetime(2026,1,7,tzinfo=timezone.utc))
    assert snapshot.active_cell_count==1 and snapshot.cell_states[0].brightness==.83 and snapshot.cell_states[0].evidence_ids==(obs.evidence_id,)


def test_semantic_components_both_required_and_acknowledgment_not_evidence(catalog):
    from eidos.hlm.resolver import resolve_semantic_statement
    from eidos.pdm.catalog_matching import SEMANTIC_OBSERVATION_VERSION,SemanticComponentSupport,project_semantic_catalog
    from dataclasses import replace
    text="속도를 조절하여 쓰는 것을 선호합니다."
    old=_observation(text,"component")
    obs=replace(old,observation_version=SEMANTIC_OBSERVATION_VERSION,hlm_resolution=resolve_semantic_statement(old.evidence_id,text,EvidenceContext(speaker="user",observation_type="direct_user",source_time_utc=old.source_time_utc)))
    meaning=next(m for m in catalog.meanings if m.production_id=="pdm:v0.7-m4/preferences/r01/m003")
    a=(1.0,)+(0.0,)*1023; b=(0.0,1.0)+(0.0,)*1022
    class Mismatch:
        def embed_many(self,texts): return tuple(a if i==0 else b for i,_ in enumerate(texts))
    r=project_semantic_catalog((obs,),catalog,evidence_texts={obs.evidence_id:text},candidates={obs.observation_id:(_hit(obs,meaning,.91),)},evidence_vectors={obs.observation_id:a},component_support=SemanticComponentSupport(Mismatch()))
    assert not r.memberships and len(r.unassigned)==1
    assert resolve_semantic_statement("e","좋아요",EvidenceContext(speaker="user",observation_type="direct_user")).decision=="abstain"
    assert resolve_semantic_statement("e","아름다운 환경을 좋아합니다",EvidenceContext(speaker="assistant",observation_type="direct_user")).reason_code=="non_user_authored"


def test_owner_resemblance_low_similarity_and_question_not_preference(catalog):
    from eidos.hlm.resolver import resolve_semantic_statement
    from eidos.pdm.catalog_matching import SEMANTIC_OBSERVATION_VERSION,SIMILARITY_CROSSWALK_VERSION,project_similarity_catalog
    from dataclasses import replace
    preference=next(m for m in catalog.meanings if m.production_id=="pdm:v0.7-m4/preferences/r01/m003")
    interest=next(m for m in catalog.meanings if m.production_id.startswith("pdm:v0.7-m4/interest_topics/"))
    texts=("속도를 조절하여 쓰는 것을 선호합니다.","속도를 조절하면 어떤 장점이 있나요?")
    obs=[]
    for i,t in enumerate(texts):
        old=_observation(t,f"resemblance-{i}"); obs.append(replace(old,observation_version=SEMANTIC_OBSERVATION_VERSION,hlm_resolution=resolve_semantic_statement(old.evidence_id,t,EvidenceContext(speaker="user",observation_type="direct_user",source_time_utc=old.source_time_utc))))
    result=project_similarity_catalog(obs,catalog,evidence_texts={o.evidence_id:t for o,t in zip(obs,texts)},candidates={obs[0].observation_id:(_hit(obs[0],preference,.23),),obs[1].observation_id:(_hit(obs[1],preference,.95),_hit(obs[1],interest,.19))})
    assert {m.slot_id for m in result.memberships}=={preference.production_id,interest.production_id}
    snap=aggregate_approved(result.observations,result.memberships,result.unassigned,selection_version="resemblance",crosswalk_version=SIMILARITY_CROSSWALK_VERSION,start_utc=datetime(2026,1,6,tzinfo=timezone.utc),end_utc=datetime(2026,1,7,tzinfo=timezone.utc))
    assert {c.slot_id:display_brightness(c.brightness) for c in snap.cell_states}=={preference.production_id:23,interest.production_id:19}


def test_resemblance_fanout_uses_relative_floor_and_limit(catalog):
    from dataclasses import replace
    from eidos.hlm.resolver import resolve_semantic_statement
    from eidos.pdm.catalog_matching import SEMANTIC_OBSERVATION_VERSION, SIMILARITY_CROSSWALK_VERSION, project_similarity_catalog
    text = "속도를 조절하여 쓰는 것을 선호합니다."
    old = _observation(text, "multi-resemblance")
    obs = replace(old, observation_version=SEMANTIC_OBSERVATION_VERSION, hlm_resolution=resolve_semantic_statement(old.evidence_id,text,EvidenceContext(speaker="user",observation_type="direct_user",source_time_utc=old.source_time_utc)))
    meanings = [m for m in catalog.meanings if "/preferences/" in m.production_id][:12]
    def project(scores):
        return project_similarity_catalog((obs,),catalog,evidence_texts={obs.evidence_id:text},candidates={obs.observation_id:tuple(_hit(obs,m,score) for m,score in zip(meanings,scores))})
    result = project([.5,.4,.399])
    assert len(result.memberships) == 2
    snap = aggregate_approved(result.observations,result.memberships,result.unassigned,selection_version="multi",crosswalk_version=SIMILARITY_CROSSWALK_VERSION,start_utc=datetime(2026,1,6,tzinfo=timezone.utc),end_utc=datetime(2026,1,7,tzinfo=timezone.utc))
    assert sorted(display_brightness(c.brightness) for c in snap.cell_states)==[40,50]
    assert all(c.frequency == 1 and c.observation_count == 1 for c in snap.cell_states)
    assert len(project([.5]*12).memberships)==10


def test_multilingual_utterance_axes_and_versioned_project(catalog):
    from dataclasses import replace
    from eidos.hlm.resolver import multilingual_semantic_axes, resolve_multilingual_statement, MULTILINGUAL_RESOLVER_VERSION
    from eidos.pdm.catalog_matching import MULTILINGUAL_OBSERVATION_VERSION, MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION, project_similarity_catalog
    examples = {
        "I prefer quiet music.": "preferences",
        "I want to launch a useful service.": "goals_aspirations",
        "I am curious about biology.": "interest_topics",
        "I research the underlying mechanism.": "inquiry_depth",
        "I love beautiful visual design.": "aesthetics_expression",
        "Honesty is important to me.": "core_values",
        "I choose efficiency as my priority.": "decision_criteria",
        "I am motivated by my purpose.": "motivation_drivers",
        "I think through each assumption.": "thinking_style",
        "I feel anxious about this.": "emotional_responses",
        "I practice every day.": "behavior_patterns",
        "I collaborate with my team.": "relationship_style",
        "조화가 important to me.": "core_values",
    }
    for sentence, axis in examples.items():
        assert axis in multilingual_semantic_axes(sentence)
    assert multilingual_semantic_axes("Could you explain a preference") == {"interest_topics", "inquiry_depth"}
    ctx = EvidenceContext(speaker="user",observation_type="direct_user")
    for sentence, reason in [("Thank you","unsupported"),("I don't love that music","negated"),("She said she loves music","quoted"),("Maybe I would like it","ambiguous")]:
        assert resolve_multilingual_statement("x", sentence, ctx).reason_code == reason
    assert resolve_multilingual_statement("x","I love jazz",EvidenceContext(speaker="assistant",observation_type="direct_user")).reason_code=="non_user_authored"
    raw = "I love beautiful music."
    prev = _observation(raw,"multilingual")
    obs = replace(prev, observation_version=MULTILINGUAL_OBSERVATION_VERSION, hlm_resolution=resolve_multilingual_statement(prev.evidence_id,raw,EvidenceContext(speaker="user",observation_type="direct_user",source_time_utc=prev.source_time_utc)))
    preference=next(m for m in catalog.meanings if "/preferences/" in m.production_id)
    aesthetics=next(m for m in catalog.meanings if "/aesthetics_expression/" in m.production_id)
    unrelated=next(m for m in catalog.meanings if "/relationship_style/" in m.production_id)
    result=project_similarity_catalog((obs,),catalog,evidence_texts={obs.evidence_id:raw},candidates={obs.observation_id:(_hit(obs,preference,.5),_hit(obs,aesthetics,.4),_hit(obs,unrelated,.9))},multilingual=True)
    assert {m.slot_id for m in result.memberships}=={preference.production_id,aesthetics.production_id}
    assert obs.hlm_resolution.resolver_version==MULTILINGUAL_RESOLVER_VERSION
    snap=aggregate_approved(result.observations,result.memberships,result.unassigned,selection_version="multilingual",crosswalk_version=MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,start_utc=datetime(2026,1,6,tzinfo=timezone.utc),end_utc=datetime(2026,1,7,tzinfo=timezone.utc))
    assert sorted(display_brightness(c.brightness) for c in snap.cell_states)==[40,50]
