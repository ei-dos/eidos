"""Bounded native-language and local-context HLM resolution."""

import re

from eidos.hlm.embedding import EmbeddingModel, cosine_similarity

CATALOG_VERSION = "hlm-catalog:m2-fixture:v0.1.0"
RESOLVER_VERSION = "hlm-resolver:m2-fixture:v0.1.0"
CONTEXTUAL_RESOLVER_VERSION = "hlm-resolver:v0.7-m2-local-context:v1"
CONTROL_PREFERENCE_CATALOG_VERSION = "hlm-catalog:v0.7-m5-control-preference:v1"
CONTROL_PREFERENCE_RESOLVER_VERSION = "hlm-resolver:v0.7-m5-control-preference:v1"
CONTROL_PREFERENCE_CONCEPT = "hlm:concept:preference:controllable-environment"

MUSIC_PREFERENCE = "hlm:concept:preference:music"
CAREER_DATA_ENGINEERING = "hlm:concept:goal:career:data-engineering"

from eidos.hlm.models import Decision as Decision
from eidos.hlm.models import EvidenceContext as EvidenceContext
from eidos.hlm.models import HLMExclusion as HLMExclusion
from eidos.hlm.models import HLMResolution as HLMResolution
from eidos.hlm.models import ResolverResult as ResolverResult

_SUPPORTED_MUSIC = re.compile(
    r"^(?:나는 |저는 )?음악(?:을|이| 감상을| 듣는 것을| 듣는 걸)?\s*"
    r"(?:좋아해(?:요)?|좋아요|즐겨(?:요)?|즐긴다|듣는 것을 좋아해(?:요)?|듣는 걸 좋아해(?:요)?)\.?$"
)
_NEGATION = re.compile(r"안\s*좋아|좋아하지\s*않|싫어|관심\s*없|아니|\bnot\b|\bdon't\b", re.I)
_QUOTE = re.compile(r'["“”]|(?:라고|이라고)\s*(?:말|했|한)')
_CONTROL_PREFERENCE = re.compile(
    r"^(?:저는|나는) (?:강도를|음량을|볼륨을|순서를) 조절할 수 있어서 "
    r"이 (?:환경이|방식이) (?:좋아요|선호해요)\.$"
)
_HYPOTHETICAL = re.compile(r"지도 몰라|것 같|아마|만약|(?:할|면) 수도")


def resolve_control_preference(
    evidence_id: str, utterance: str, context: EvidenceContext,
) -> ResolverResult:
    """Resolve only the PM01-approved synthetic preference/control rationale."""
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise ValueError("evidence_id must be non-empty")
    if not isinstance(utterance, str) or not utterance.strip():
        raise ValueError("utterance must be non-empty")
    if not isinstance(context, EvidenceContext):
        raise TypeError("context must be EvidenceContext")
    if context.speaker != "user":
        return HLMExclusion(
            evidence_id, CONTROL_PREFERENCE_CATALOG_VERSION,
            CONTROL_PREFERENCE_RESOLVER_VERSION, "non_user_authored",
        )
    if context.conflicting:
        reason = "conflicting"
    elif context.uncertain or _HYPOTHETICAL.search(utterance):
        reason = "ambiguous"
    elif context.negated or context.observation_type == "negated_user" or _NEGATION.search(utterance):
        reason = "negated"
    elif (context.observation_type != "direct_user" or context.attributed_speaker is not None
          or context.user_adopted or _QUOTE.search(utterance)):
        reason = "quoted"
    elif _CONTROL_PREFERENCE.fullmatch(utterance.strip()):
        return _resolution(
            evidence_id, "mapped", CONTROL_PREFERENCE_CONCEPT, (CONTROL_PREFERENCE_CONCEPT,), "direct_support",
            catalog_version=CONTROL_PREFERENCE_CATALOG_VERSION,
            resolver_version=CONTROL_PREFERENCE_RESOLVER_VERSION,
        )
    else:
        reason = "unsupported"
    return _resolution(
        evidence_id, "abstain", None, (), reason,
        catalog_version=CONTROL_PREFERENCE_CATALOG_VERSION,
        resolver_version=CONTROL_PREFERENCE_RESOLVER_VERSION,
    )


def resolve_contextual_candidate(
    evidence_id: str, utterance: str, context: EvidenceContext,
    embedding: EmbeddingModel,
) -> ResolverResult:
    """Resolve only direct, explicit synthetic support within the existing catalog.

    Semantic similarity is a bounded dissimilarity check after explicit source
    support. This is neither a general Korean interpreter nor an ontology map.
    The existing PDM crosswalk independently checks the supported resolution.
    """
    if not isinstance(evidence_id, str) or not evidence_id:
        raise ValueError("evidence_id must be a non-empty string")
    if not isinstance(utterance, str) or not utterance.strip():
        raise ValueError("utterance must be non-empty text")
    if not isinstance(context, EvidenceContext):
        raise TypeError("context must be EvidenceContext")
    if context.speaker != "user":
        return HLMExclusion(evidence_id, CATALOG_VERSION, CONTEXTUAL_RESOLVER_VERSION, "non_user_authored")

    reason = "unsupported"
    if context.uncertain:
        reason = "ambiguous"
    elif context.conflicting:
        reason = "conflicting"
    elif context.negated or context.observation_type == "negated_user" or _NEGATION.search(utterance):
        reason = "negated"
    elif (context.observation_type != "direct_user"
          or (context.attributed_speaker is not None and not context.user_adopted)
          or (_QUOTE.search(utterance) and not context.user_adopted)):
        reason = "quoted" if context.attributed_speaker or _QUOTE.search(utterance) else "unsupported"
    else:
        supported_text = utterance.strip()
        if context.user_adopted and supported_text.startswith(('"', '“')) and supported_text.endswith(('"', '”')):
            supported_text = supported_text[1:-1]
        if not _SUPPORTED_MUSIC.fullmatch(supported_text):
            return _resolution(
                evidence_id, "abstain", None, (), "unsupported",
                resolver_version=CONTEXTUAL_RESOLVER_VERSION,
            )
        similarity = cosine_similarity(embedding.embed(supported_text), embedding.embed("음악을 좋아해."))
        if similarity >= 0.60:
            return _resolution(
                evidence_id, "mapped", MUSIC_PREFERENCE, (MUSIC_PREFERENCE,), "direct_support",
                resolver_version=CONTEXTUAL_RESOLVER_VERSION,
            )
        reason = "dissimilar"
    return _resolution(
        evidence_id, "abstain", None, (), reason,
        resolver_version=CONTEXTUAL_RESOLVER_VERSION,
    )

def _resolution(
    evidence_id: str,
    decision: Decision,
    concept_id: str | None,
    candidate_ids: tuple[str, ...],
    reason_code: str,
    *,
    catalog_version: str = CATALOG_VERSION,
    resolver_version: str = RESOLVER_VERSION,
) -> HLMResolution:
    return HLMResolution(
        resolution_id=f"hlm-resolution:{resolver_version}:{evidence_id}",
        evidence_id=evidence_id,
        catalog_version=catalog_version,
        resolver_version=resolver_version,
        decision=decision,
        concept_id=concept_id,
        candidate_ids=candidate_ids,
        reason_code=reason_code,
        confidence=None,
    )




def resolve_native_catalog_utterance(
    evidence_id: str, source_role: str, utterance: str
) -> ResolverResult:
    """Resolve the single E77 synthetic utterance against the existing catalog.

    This narrow semantic allowlist keeps the exercise deterministic and does
    not infer a concept from arbitrary native content. It is not a rights check.
    """
    if not isinstance(evidence_id, str) or not evidence_id:
        raise ValueError("evidence_id must be a non-empty string")
    if source_role != "user":
        return HLMExclusion(
            evidence_id=evidence_id,
            catalog_version=CATALOG_VERSION,
            resolver_version=RESOLVER_VERSION,
            reason_code="non_user_authored",
        )
    if utterance == "I enjoy listening to music.":
        return _resolution(
            evidence_id, "mapped", MUSIC_PREFERENCE, (MUSIC_PREFERENCE,), "direct_support"
        )
    return _resolution(evidence_id, "abstain", None, (), "unsupported")


CATALOG_STATEMENT_VERSION = "hlm-catalog:explicit-self-report:v1"
CATALOG_RESOLVER_VERSION = "hlm-resolver:explicit-self-report:v1"
SELF_REPORT_CONCEPT = "hlm:concept:explicit-self-report"
_DIRECT_SELF = re.compile(r"^(?:저는|나는|제가|내가)\s+")
# Reject uncertain or attributed statements before candidate retrieval.
_UNSUPPORTED_CONTEXT = re.compile(
    r"[?？\n;；]|(?:않|못하|아니|싫|안\s|라고|이라며|타인|다른 사람|"
    r"만약|가정|예를 들어|것 같|지도 몰|아마|하지만|그러나|반면|"
    r"라고 생각하는 사람|라고 말한)", re.I
)

def resolve_catalog_statement(evidence_id: str, utterance: str, context: EvidenceContext) -> ResolverResult:
    """Recognize explicit authored statements, not arbitrary fluent text or PDM slots."""
    existing = resolve_control_preference(evidence_id, utterance, context)
    if isinstance(existing, HLMExclusion) or existing.decision == "mapped":
        return existing
    if (existing.reason_code != "unsupported" or not _DIRECT_SELF.match(utterance.strip())
            or _UNSUPPORTED_CONTEXT.search(utterance)):
        return existing
    return _resolution(evidence_id, "broader", SELF_REPORT_CONCEPT, (SELF_REPORT_CONCEPT,),
                       "explicit_self_report", catalog_version=CATALOG_STATEMENT_VERSION,
                       resolver_version=CATALOG_RESOLVER_VERSION)

# Actual conversation evidence: questions and requests convey observed inquiry
# and interests without claiming an enduring trait. No assistant text is scored.
SEMANTIC_CATALOG_VERSION = "hlm-catalog:authored-utterance:v2"
SEMANTIC_RESOLVER_VERSION = "hlm-resolver:authored-utterance:v2"
SEMANTIC_CONCEPT = "hlm:concept:authored-utterance"
_SEMANTIC_NOISE = re.compile(r"^(?:네|예|응|아니요|좋아요|좋습니다|알겠어요|알겠습니다|그래요|고마워요|감사합니다|ㅇㅋ|ok|yes|no|thanks|thank you|음|흠|맞아요|맞습니다|계속|진행해주세요|부탁해요|해주세요)[\s.!?~…😊👍]*$", re.I)
_SEMANTIC_QUESTION = re.compile(r"[?？]|(?:인가요|나요|까요|는지|알려주세요|설명해|알아봐|궁금|찾아봐|확인해|추천해)")
_SEMANTIC_AXES = {
    "preferences": re.compile(r"좋아|선호|마음에|즐겨|취향|싫어|원해"),
    "goals_aspirations": re.compile(r"목표|이루고|달성|완성|출시|희망|되고 싶|하고 싶|원합니다"),
    "interest_topics": re.compile(r"관심|궁금|알고 싶|알아봐|알려"),
    "inquiry_depth": re.compile(r"왜|어떻게|이유|차이|원리|구조|자세히|설명|비교|확인|분석|왜냐"),
    "aesthetics_expression": re.compile(r"아름답|미적|표현|디자인|문장|창작|분위기|색상|시각"),
    "core_values": re.compile(r"가치|소중|중요|원칙|신념|정직|조화|책임"),
    "decision_criteria": re.compile(r"선택|결정|기준|방식|최소화|우선|비용|효율|적합|판단"),
    "motivation_drivers": re.compile(r"동기|의욕|욕구|목적으로|이유로|때문에"),
    "thinking_style": re.compile(r"생각|추론|가설|논리|판단|구조|원인|설계|문제|분석"),
    "emotional_responses": re.compile(r"느껴|느꼈|기분|기쁘|슬퍼|불안|걱정|답답|아쉽|감동"),
    "behavior_patterns": re.compile(r"매일|반복|습관|꾸준|실행했|진행했|사용했|하고 있|했어요|했습니다"),
    "relationship_style": re.compile(r"함께|관계|소통|협력|가족|친구|여자친구|팀|협업"),
}

def semantic_axes(utterance: str) -> frozenset[str]:
    """Speech-act constrained axes, not personality classifications."""
    value = utterance.strip()
    if len(re.findall(r"[\w가-힣]", value)) < 5 or _SEMANTIC_NOISE.fullmatch(value):
        return frozenset()
    query = bool(_SEMANTIC_QUESTION.search(value))
    # Questions are evidence of inquiry, not affirmative claims about traits.
    if query:
        return frozenset({"interest_topics", "inquiry_depth"})
    axes = {axis for axis, pattern in _SEMANTIC_AXES.items() if pattern.search(value)}
    return frozenset(axes or {"interest_topics"})


def resolve_semantic_statement(evidence_id: str, utterance: str, context: EvidenceContext) -> ResolverResult:
    """Qualify authored meaningful utterances while preserving exclusions."""
    if not evidence_id or not isinstance(utterance, str) or not utterance.strip():
        raise ValueError("nonempty exact user evidence is required")
    if context.speaker != "user":
        return HLMExclusion(evidence_id, SEMANTIC_CATALOG_VERSION, SEMANTIC_RESOLVER_VERSION, "non_user_authored")
    value = utterance.strip()
    axes = semantic_axes(value)
    reason = "authored_semantic_utterance"
    if context.conflicting:
        reason = "conflicting"
    elif context.uncertain or _HYPOTHETICAL.search(value):
        reason = "ambiguous"
    elif context.negated or context.observation_type == "negated_user" or (_NEGATION.search(value) and not _SEMANTIC_QUESTION.search(value)):
        reason = "negated"
    elif context.observation_type != "direct_user" or context.attributed_speaker or context.user_adopted or (value.startswith(('"','“')) and value.endswith(('"','”'))) or re.search(r"(?:라고|이라고)\s*(?:말|했|한)",value):
        reason = "quoted"
    elif re.match(r"^(?:타인은|다른 사람은|그 사람은|그는|그녀는|AI는|챗봇은)\s", value) and not _SEMANTIC_QUESTION.search(value):
        reason = "quoted"
    elif not axes:
        reason = "unsupported"
    supported = reason == "authored_semantic_utterance"
    return _resolution(evidence_id, "broader" if supported else "abstain", SEMANTIC_CONCEPT if supported else None,
                       (SEMANTIC_CONCEPT,) if supported else (), reason,
                       catalog_version=SEMANTIC_CATALOG_VERSION, resolver_version=SEMANTIC_RESOLVER_VERSION)
