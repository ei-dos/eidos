"""Data-driven candidate-to-membership gate over the approved meaning catalog.

Vector similarity retrieves candidates only. This conservative v1 matcher accepts
explicit first-person evidence with literal target and condition anchors and a
matching speech-act cue. Unresolved natural-language paraphrases remain unassigned.
No model-generated claim or similarity alone authorizes a slot.
"""
from __future__ import annotations

import re
from hashlib import sha256
from collections.abc import Mapping, Sequence

from eidos.hlm.embedding import EMBEDDING_VERSION, MODEL_REVISION
from eidos.hlm.resolver import (
    CONTROL_PREFERENCE_CONCEPT, EvidenceContext, CATALOG_RESOLVER_VERSION,
    SELF_REPORT_CONCEPT, resolve_catalog_statement,
)
from eidos.pdm.approved_bridge import APPROVED_MEANING_ID, ApprovedMeaningHit, MIN_COSINE_SIMILARITY
from eidos.pdm.crosswalk import CrosswalkProjection
from eidos.pdm.domain import (
    Membership, Observation, Unassigned, validate_memberships,
    MULTI_SIMILARITY_CROSSWALK_VERSION, MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION, MAX_RESEMBLANCE_CELLS, RELATIVE_RESEMBLANCE_FLOOR,
)
from eidos.pdm.meaning_catalog import ApprovedCatalog, ApprovedMeaning, load_approved_catalog
from eidos.paths import ONTOLOGY_CATALOG_ROOT

CATALOG_CROSSWALK_VERSION = "pdm-crosswalk:approved-catalog-explicit:v1"
CATALOG_OBSERVATION_VERSION = "pdm-observation-rule:approved-catalog-explicit:v1"
CATALOG_SELECTION_VERSION = "pdm-selection:approved-catalog-explicit:v1"

# An axis cue corroborates both anchors; isolated topical mention is not support.
_AXIS_CUES = {
    "preferences": r"(?:좋아|선호|즐겨)",
    "goals_aspirations": r"(?:목표|이루고 싶|달성하고 싶|도달하고 싶)",
    "interest_topics": r"(?:관심이|관심을|관심 있어)",
    "inquiry_depth": r"(?:확인했|알아냈|질문했|조사했|살펴봤)",
    "aesthetics_expression": r"(?:표현했|표현하고|창작했|아름답게|미적으로)",
    "core_values": r"(?:중요하게|가치 있게|소중하게|신념)",
    "decision_criteria": r"(?:기준으로|결정했|선택했|판단했)",
    "motivation_drivers": r"(?:때문에|동기로|이유로)",
    "thinking_style": r"(?:생각했|추론했|판단해|해석했)",
    "emotional_responses": r"(?:느꼈|기분이|감정을|감동했)",
    "behavior_patterns": r"(?:반복했|습관|매일|꾸준히)",
    "relationship_style": r"(?:함께|관계에서|소통했|협력했)",
}
_PATTERNS = {axis: re.compile(pattern) for axis, pattern in _AXIS_CUES.items()}

def _axis(meaning: ApprovedMeaning) -> str:
    return meaning.production_id.split("/")[1]

def _literal_support(text: str, meaning: ApprovedMeaning) -> bool:
    axis = _axis(meaning)
    pattern = _PATTERNS.get(axis)
    if pattern is None or not pattern.search(text):
        return False
    # Competing speech acts in the same non-segmented evidence are ambiguous.
    # The same word may occur in two cues; accept only independently clear support.
    if any(other != axis and cue.search(text) for other, cue in _PATTERNS.items()):
        return False
    if meaning.target_or_focus is not None and meaning.qualifying_condition is not None:
        return meaning.target_or_focus in text and meaning.qualifying_condition in text
    # An atomic meaning requires its full discriminating label, not a topic token.
    return meaning.label in text

def accepted_membership(
    observation: Observation, text: str, catalog: ApprovedCatalog,
    hits: Sequence[ApprovedMeaningHit],
    *, meanings_by_id: Mapping[str, ApprovedMeaning],
) -> Membership | None:
    if (observation.observation_type != "direct_user" or observation.source_role != "user"
            or observation.attributed_speaker is not None or observation.user_adopted
            or observation.observation_version != CATALOG_OBSERVATION_VERSION
            or len(text) != observation.evidence_end - observation.evidence_start
            or sha256(text.encode("utf-8")).hexdigest() != observation.evidence_sha256_utf8):
        return None
    resolution = resolve_catalog_statement(observation.evidence_id, text, EvidenceContext(
        speaker="user", observation_type="direct_user", source_time_utc=observation.source_time_utc))
    if resolution != observation.hlm_resolution:
        return None
    supported = []
    for hit in hits:
        meaning = meanings_by_id.get(hit.meaning_id)
        if (meaning is None or hit.evidence_id != observation.evidence_id
                or hit.observation_id != observation.observation_id
                or hit.map_version != catalog.map_version or hit.model_revision != MODEL_REVISION
                or meaning.definition_sha256 != hit.definition_sha256
                or hit.cosine_similarity < MIN_COSINE_SIMILARITY):
            continue
        is_control = (resolution.decision == "mapped"
                      and resolution.concept_id == CONTROL_PREFERENCE_CONCEPT
                      and meaning.production_id == APPROVED_MEANING_ID)
        is_explicit = (resolution.decision == "broader"
                       and resolution.concept_id == SELF_REPORT_CONCEPT
                       and resolution.resolver_version == CATALOG_RESOLVER_VERSION
                       and _literal_support(text, meaning))
        if is_control or is_explicit:
            supported.append((hit, meaning))
    if len(supported) != 1:
        return None
    hit, meaning = supported[0]
    return Membership(observation.observation_id, hit.meaning_id, catalog.map_version,
                      CATALOG_CROSSWALK_VERSION, "supported_hlm_with_similarity_candidate", 1.0,
                      hit.cosine_similarity, MODEL_REVISION, EMBEDDING_VERSION, meaning.rule_sha256)

def project_catalog(
    observations: Sequence[Observation], catalog: ApprovedCatalog,
    *, evidence_texts: Mapping[str, str], candidates: Mapping[str, Sequence[ApprovedMeaningHit]],
) -> CrosswalkProjection:
    # The application loads the byte-verified approved catalog and stored rights before invoking this policy.
    meanings = {item.production_id: item for item in catalog.meanings}
    if (catalog != load_approved_catalog(ONTOLOGY_CATALOG_ROOT)
            or len(meanings) != catalog.approved_count or catalog.approved_count != 10800):
        raise ValueError("the complete approved meaning catalog is required")
    memberships = []
    unassigned = []
    for observation in observations:
        match = accepted_membership(observation, evidence_texts.get(observation.evidence_id, ""), catalog,
                                    candidates.get(observation.observation_id, ()), meanings_by_id=meanings)
        if match is not None:
            memberships.append(match)
        else:
            reason = getattr(observation.hlm_resolution, "reason_code", None)
            unassigned.append(Unassigned(observation.observation_id,
                                         "ambiguous" if reason in ("ambiguous", "conflicting") else "unsupported"))
    validate_memberships(memberships, unassigned=unassigned)
    return CrosswalkProjection(tuple(observations), tuple(memberships), tuple(unassigned))

# A versioned interpretation of the same approved definitions: similarity and
# independent target/condition support replace literal phrase coincidence.
SEMANTIC_CROSSWALK_VERSION = "pdm-crosswalk:approved-catalog-semantic:v2"
SEMANTIC_OBSERVATION_VERSION = "pdm-observation-rule:approved-catalog-semantic:v2"
SEMANTIC_SELECTION_VERSION = "pdm-selection:approved-catalog-semantic:v2"
SEMANTIC_REASON = "authored_semantic_similarity_with_supported_components"


class SemanticComponentSupport:
    """Reuse the same local model and memoize catalog-only component vectors."""
    def __init__(self, embedder):
        self.embedder = embedder
        self._vectors = {}

    def supports(self, vector, meaning):
        from eidos.hlm.embedding import cosine_similarity
        if meaning.target_or_focus is None and meaning.qualifying_condition is None:
            return True  # Atomic definition: whole-meaning score is its support.
        if not meaning.target_or_focus or not meaning.qualifying_condition:
            return False
        condition = meaning.definition.split("관찰이다:",1)[-1].strip() if "관찰이다:" in meaning.definition else meaning.qualifying_condition
        parts = (meaning.target_or_focus, condition)
        missing = tuple(dict.fromkeys(p for p in parts if p not in self._vectors))
        if missing:
            embed_many = getattr(self.embedder,"embed_many",None)
            encoded = embed_many(missing) if callable(embed_many) else tuple(self.embedder.embed(p) for p in missing)
            if len(encoded)!=len(missing): raise ValueError("semantic component batch mismatch")
            self._vectors.update(zip(missing,encoded,strict=True))
        return all(cosine_similarity(vector,self._vectors[p]) >= MIN_COSINE_SIMILARITY for p in parts)


def project_semantic_catalog(observations, catalog, *, evidence_texts, candidates, evidence_vectors, component_support):
    """Keep one best source-grounded semantic link or an explicit abstention."""
    from eidos.hlm.resolver import resolve_semantic_statement, semantic_axes, SEMANTIC_CONCEPT
    meanings = {item.production_id:item for item in catalog.meanings}
    if catalog != load_approved_catalog(ONTOLOGY_CATALOG_ROOT) or len(meanings)!=10800:
        raise ValueError("the complete approved meaning catalog is required")
    memberships=[]; unassigned=[]
    for observation in observations:
        raw=evidence_texts.get(observation.evidence_id,""); resolution=observation.hlm_resolution
        if (observation.source_role!="user" or observation.observation_type!="direct_user"
                or observation.attributed_speaker is not None or observation.user_adopted
                or observation.observation_version!=SEMANTIC_OBSERVATION_VERSION or not raw
                or len(raw)!=observation.evidence_end-observation.evidence_start
                or sha256(raw.encode('utf-8')).hexdigest()!=observation.evidence_sha256_utf8
                or resolution!=resolve_semantic_statement(observation.evidence_id,raw,EvidenceContext(speaker="user",observation_type="direct_user",source_time_utc=observation.source_time_utc))):
            raise ValueError("semantic projection evidence identity mismatch")
        accepted=None
        vector=evidence_vectors.get(observation.observation_id)
        if resolution.decision=="broader" and resolution.concept_id==SEMANTIC_CONCEPT and vector is not None:
            axes=semantic_axes(raw); eligible=[]
            for hit in candidates.get(observation.observation_id,()):
                meaning=meanings.get(hit.meaning_id)
                if (meaning is None or _axis(meaning) not in axes or hit.evidence_id!=observation.evidence_id
                        or hit.observation_id!=observation.observation_id or hit.map_version!=catalog.map_version
                        or hit.model_revision!=MODEL_REVISION or hit.definition_sha256!=meaning.definition_sha256
                        or hit.cosine_similarity<MIN_COSINE_SIMILARITY): continue
                eligible.append((hit,meaning))
            # Bound costly component checks while using the original similarity.
            for hit,meaning in sorted(eligible,key=lambda pair:(-pair[0].cosine_similarity,pair[0].meaning_id))[:5]:
                if component_support.supports(vector,meaning):
                    accepted=Membership(observation.observation_id,hit.meaning_id,catalog.map_version,
                                        SEMANTIC_CROSSWALK_VERSION,SEMANTIC_REASON,1.0,hit.cosine_similarity,
                                        MODEL_REVISION,EMBEDDING_VERSION,meaning.rule_sha256)
                    break
        if accepted is not None: memberships.append(accepted)
        else: unassigned.append(Unassigned(observation.observation_id,"ambiguous" if resolution.reason_code in ("ambiguous","conflicting") else "unsupported"))
    validate_memberships(memberships,unassigned=unassigned)
    return CrosswalkProjection(tuple(observations),tuple(memberships),tuple(unassigned))


# Owner-selected v3: a lit cell represents observed semantic resemblance, not
# the assertion that a composed condition is true or a fixed personality trait.
SINGLE_SIMILARITY_CROSSWALK_VERSION = "pdm-crosswalk:approved-catalog-resemblance:v3"
SIMILARITY_CROSSWALK_VERSION = MULTI_SIMILARITY_CROSSWALK_VERSION
SIMILARITY_CROSSWALK_VERSIONS = frozenset({
    SINGLE_SIMILARITY_CROSSWALK_VERSION,
    SIMILARITY_CROSSWALK_VERSION,
    MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION,
})
# Semantic snapshots aggregate all selected aliases and use similarity-based
# intensity, including the stricter semantic crosswalk that predates resemblance.
SEMANTIC_AGGREGATE_CROSSWALK_VERSIONS = SIMILARITY_CROSSWALK_VERSIONS | {
    SEMANTIC_CROSSWALK_VERSION,
}
MULTILINGUAL_OBSERVATION_VERSION = "pdm-observation-rule:approved-catalog-ko-en:v3"
MULTILINGUAL_SELECTION_VERSION = "pdm-selection:approved-catalog-resemblance:v5"
SIMILARITY_SELECTION_VERSION = "pdm-selection:approved-catalog-resemblance:v4"
SIMILARITY_REASON = "authored_text_semantic_resemblance_not_trait"
MIN_VISIBLE_SIMILARITY = 0.005

def project_similarity_catalog(observations,catalog,*,evidence_texts,candidates,multilingual=False):
    from eidos.hlm.resolver import resolve_semantic_statement, semantic_axes, resolve_multilingual_statement, multilingual_semantic_axes, SEMANTIC_CONCEPT
    resolver = resolve_multilingual_statement if multilingual else resolve_semantic_statement
    axis_resolver = multilingual_semantic_axes if multilingual else semantic_axes
    observation_version = MULTILINGUAL_OBSERVATION_VERSION if multilingual else SEMANTIC_OBSERVATION_VERSION
    crosswalk_version = MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION if multilingual else SIMILARITY_CROSSWALK_VERSION
    meanings={m.production_id:m for m in catalog.meanings}
    if catalog!=load_approved_catalog(ONTOLOGY_CATALOG_ROOT) or len(meanings)!=10800:
        raise ValueError("complete approved meaning catalog required")
    memberships=[]; unassigned=[]
    for obs in observations:
        raw=evidence_texts.get(obs.evidence_id,""); resolution=obs.hlm_resolution
        if (obs.source_role!="user" or obs.observation_type!="direct_user" or obs.attributed_speaker is not None or obs.user_adopted
                or obs.observation_version!=observation_version or not raw
                or len(raw)!=obs.evidence_end-obs.evidence_start or sha256(raw.encode("utf-8")).hexdigest()!=obs.evidence_sha256_utf8
                or resolution!=resolver(obs.evidence_id,raw,EvidenceContext(speaker="user",observation_type="direct_user",source_time_utc=obs.source_time_utc))):
            raise ValueError("semantic resemblance evidence identity mismatch")
        selected=[]; axes=axis_resolver(raw)
        if resolution.decision=="broader" and resolution.concept_id==SEMANTIC_CONCEPT:
            for hit in candidates.get(obs.observation_id,()):
                meaning=meanings.get(hit.meaning_id)
                if (meaning is None or _axis(meaning) not in axes or hit.evidence_id!=obs.evidence_id or hit.observation_id!=obs.observation_id
                        or hit.map_version!=catalog.map_version or hit.model_revision!=MODEL_REVISION or hit.definition_sha256!=meaning.definition_sha256
                        or round(hit.cosine_similarity*100)<=0): continue
                selected.append((hit,meaning))
        if selected:
            ranked = sorted(selected, key=lambda pair: (-pair[0].cosine_similarity, pair[0].meaning_id))
            floor = ranked[0][0].cosine_similarity * RELATIVE_RESEMBLANCE_FLOOR
            seen = set()
            for hit, meaning in ranked:
                if hit.cosine_similarity < floor or len(seen) >= MAX_RESEMBLANCE_CELLS:
                    break
                if hit.meaning_id in seen:
                    continue
                seen.add(hit.meaning_id)
                memberships.append(Membership(obs.observation_id,hit.meaning_id,catalog.map_version,crosswalk_version,SIMILARITY_REASON,1.0,hit.cosine_similarity,MODEL_REVISION,EMBEDDING_VERSION,meaning.rule_sha256))
        else:
            unassigned.append(Unassigned(obs.observation_id,"ambiguous" if resolution.reason_code in ("ambiguous","conflicting") else "unsupported"))
    validate_memberships(memberships,unassigned=unassigned)
    return CrosswalkProjection(tuple(observations),tuple(memberships),tuple(unassigned))
