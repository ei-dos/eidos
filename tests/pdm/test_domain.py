from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
from pathlib import Path

import pytest

from eidos.hlm import resolve_fixture_candidate
from eidos.ingestion import EvidenceSpan, parse_document
from eidos.ingestion.parser import IngestedMessage
from eidos.pdm import (
    Membership,
    Observation,
    Unassigned,
    observation_from_evidence,
    validate_memberships,
)

FIXTURE = Path(__file__).parents[1] / "fixtures" / "m1_synthetic.json"
OBSERVATION_VERSION = "pdm-observation-rule:m2-fixture:v0.1.0"
MAP_VERSION = "pdm-map:m2-fixture:v0.1.0"
CROSSWALK_VERSION = "pdm-crosswalk:m2-fixture:v0.1.0"


def _fixture_observations() -> dict[str, Observation]:
    conversation = parse_document(FIXTURE.read_bytes())
    messages = {message.source_message_id: message for message in conversation.messages}
    result: dict[str, Observation] = {}
    for span in conversation.evidence_spans:
        message = messages[span.source_message_id]
        observation = observation_from_evidence(
            message,
            span,
            resolver=resolve_fixture_candidate, observation_id=f"pdm-observation:{span.evidence_id}",
            observation_type="direct_user",
            observation_version=OBSERVATION_VERSION,
            source_id=conversation.provenance.source_id,
            source_revision=conversation.provenance.source_revision,
        )
        if observation is not None:
            result[span.evidence_id] = observation
    return result


def _membership(
    observation_id: str,
    slot_id: str,
    *,
    weight: float = 1.0,
    map_version: str = MAP_VERSION,
    crosswalk_version: str = CROSSWALK_VERSION,
) -> Membership:
    return Membership(
        observation_id=observation_id,
        slot_id=slot_id,
        map_version=map_version,
        crosswalk_version=crosswalk_version,
        reason="fixture_direct_support",
        weight=weight,
    )


def test_fixture_user_evidence_eligibility_and_e4_unassigned_without_membership():
    observations = _fixture_observations()

    assert set(observations) == {"E1", "E2", "E3", "E4", "E5"}
    assert all(observations[evidence_id].hlm_resolution.decision == "mapped" for evidence_id in ("E1", "E2", "E3", "E5"))
    assert observations["E4"].hlm_resolution.decision == "abstain"
    unassigned = Unassigned(observations["E4"].observation_id, "ambiguous")

    slots = {"E1": "pdm-fixture:A", "E2": "pdm-fixture:B", "E3": "pdm-fixture:A", "E5": "pdm-fixture:A"}
    memberships = [
        _membership(observations[evidence_id].observation_id, slots[evidence_id])
        for evidence_id in slots
    ]
    validate_memberships(memberships, unassigned=(unassigned,))
    assert all(item.observation_id != unassigned.observation_id for item in memberships)

    with pytest.raises(ValueError, match="unassigned observation"):
        validate_memberships(
            [*memberships, _membership(unassigned.observation_id, "pdm-fixture:A")],
            unassigned=(unassigned,),
        )


def test_observation_is_immutable_and_preserves_evidence_time_and_hlm_reference():
    observation = _fixture_observations()["E1"]

    assert observation.evidence_id == "E1"
    assert observation.source_role == "user"
    assert observation.source_id == "synthetic:canonical-conversation"
    assert observation.source_revision == "1"
    assert observation.source_message_id == "M1"
    assert observation.source_message_locator == "C1/M1"
    assert observation.content_part_id == "M1-P1"
    assert observation.evidence_start == 0 and observation.evidence_end == 8
    assert observation.evidence_sha256_utf8 == "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350"
    assert observation.source_time_state == "known"
    assert observation.source_time_original == "2026-01-01T09:00:00Z"
    assert observation.source_time_zone == "UTC"
    assert observation.source_time_utc == "2026-01-01T09:00:00Z"
    assert observation.hlm_resolution.resolution_id.endswith(":E1")
    assert observation.observation_version == OBSERVATION_VERSION
    with pytest.raises(FrozenInstanceError):
        observation.observation_version = "changed"


def test_e5_preserves_unknown_time_and_valid_evidence_without_hlm():
    conversation = parse_document(FIXTURE.read_bytes())
    message = next(item for item in conversation.messages if item.source_message_id == "M4")
    span = next(item for item in conversation.evidence_spans if item.evidence_id == "E5")

    observation = observation_from_evidence(
        message,
        span,
        observation_id="pdm-observation:E5-no-hlm",
        observation_type="direct_user",
        observation_version=OBSERVATION_VERSION,
        source_id=conversation.provenance.source_id,
        source_revision=conversation.provenance.source_revision,
        resolver=None,
    )

    assert observation is not None
    assert observation.source_time_state == "unknown"
    assert observation.source_time_original is None
    assert observation.source_time_zone is None
    assert observation.source_time_utc is None
    assert observation.hlm_resolution is None
    assert observation.evidence_id == "E5"


@pytest.mark.parametrize("role", ["assistant", "tool", "system", "developer"])
def test_non_user_roles_are_excluded_before_resolution(role: str):
    conversation = parse_document(FIXTURE.read_bytes())
    message = next(item for item in conversation.messages if item.source_message_id == "M1")
    span = next(item for item in conversation.evidence_spans if item.evidence_id == "E1")
    calls: list[str] = []

    def resolver(evidence_id: str, source_role: str):
        calls.append(f"{evidence_id}:{source_role}")
        return resolve_fixture_candidate(evidence_id, source_role)

    result = observation_from_evidence(
        replace(message, role=role),
        span,
        observation_id=f"excluded:{role}",
        observation_type="direct_user",
        observation_version=OBSERVATION_VERSION,
        source_id=conversation.provenance.source_id,
        source_revision=conversation.provenance.source_revision,
        resolver=resolver,
    )

    assert result is None
    assert calls == []


def test_e6_assistant_evidence_is_excluded_before_hlm_mapping():
    conversation = parse_document(FIXTURE.read_bytes())
    message = next(item for item in conversation.messages if item.source_message_id == "M5")
    text = message.content_parts[0]["text"]
    span = EvidenceSpan(
        evidence_id="E6",
        source_message_id="M5",
        content_part_id="M5-P1",
        start=0,
        end=len(text),
        text=text,
        sha256_utf8=sha256(text.encode("utf-8")).hexdigest(),
    )
    calls: list[str] = []

    def resolver(evidence_id: str, source_role: str):
        calls.append(evidence_id)
        raise AssertionError("assistant evidence must not be sent to an HLM resolver")

    result = observation_from_evidence(
        message,
        span,
        observation_id="excluded:E6",
        observation_type="direct_user",
        observation_version=OBSERVATION_VERSION,
        source_id=conversation.provenance.source_id,
        source_revision=conversation.provenance.source_revision,
        resolver=resolver,
    )

    assert result is None
    assert calls == []


@pytest.mark.parametrize("reason", ["unsupported", "ambiguous", "unreviewed"])
def test_unassigned_accepts_only_approved_reasons(reason: str):
    assert Unassigned("observation-1", reason).reason == reason


@pytest.mark.parametrize("reason", ["conflicting", "assistant_authored", "", "unsupported "])
def test_unassigned_rejects_noncanonical_reasons(reason: str):
    with pytest.raises(ValueError, match="unassigned reason"):
        Unassigned("observation-1", reason)


def test_membership_requires_stable_ids_versions_reason_and_valid_weight():
    membership = _membership("observation-1", "slot-a", weight=0.5)
    assert membership.weight == 0.5
    assert membership.map_version == MAP_VERSION
    assert membership.crosswalk_version == CROSSWALK_VERSION

    for invalid in (float("nan"), float("inf"), -0.01, 1.01, True):
        with pytest.raises(ValueError, match="weight"):
            _membership("observation-1", "slot-a", weight=invalid)


def test_memberships_are_unique_and_per_observation_sum_cannot_exceed_one():
    first = _membership("observation-1", "slot-a", weight=0.6)
    second = _membership("observation-1", "slot-b", weight=0.4)
    validate_memberships((first, second))

    with pytest.raises(ValueError, match="duplicate membership"):
        validate_memberships((first, first))
    with pytest.raises(ValueError, match="overlap exceeds 1"):
        validate_memberships((first, _membership("observation-1", "slot-b", weight=0.41)))


def test_membership_overlap_is_scoped_to_observation_and_version_pair():
    v1_c1 = _membership(
        "observation-1", "slot-a", weight=0.7, map_version="map-v1", crosswalk_version="crosswalk-v1"
    )
    same_pair = _membership(
        "observation-1", "slot-b", weight=0.31, map_version="map-v1", crosswalk_version="crosswalk-v1"
    )
    with pytest.raises(ValueError, match="overlap exceeds 1"):
        validate_memberships((v1_c1, same_pair))

    v2_c1 = _membership(
        "observation-1", "slot-a", weight=0.7, map_version="map-v2", crosswalk_version="crosswalk-v1"
    )
    v2_c2 = _membership(
        "observation-1", "slot-b", weight=0.7, map_version="map-v2", crosswalk_version="crosswalk-v2"
    )
    validate_memberships((v1_c1, v2_c1, v2_c2))


def _quoted_evidence() -> tuple[IngestedMessage, EvidenceSpan]:
    text = "The synthetic speaker likes music."
    message = IngestedMessage(
        source_message_id="M-QUOTE",
        order=0,
        role="user",
        content_parts=({"content_part_id": "M-QUOTE-P1", "type": "text", "text": text},),
        locator="synthetic/M-QUOTE",
        source_time_original=None,
        source_time_zone=None,
        source_time_utc=None,
    )
    span = EvidenceSpan(
        evidence_id="E1",
        source_message_id="M-QUOTE",
        content_part_id="M-QUOTE-P1",
        start=0,
        end=len(text),
        text=text,
        sha256_utf8=sha256(text.encode("utf-8")).hexdigest(),
    )
    return message, span


def test_unadopted_quote_keeps_attribution_but_is_not_direct_or_mapped():
    message, span = _quoted_evidence()
    calls: list[str] = []

    def resolver(evidence_id: str, source_role: str):
        calls.append(evidence_id)
        raise AssertionError("unadopted quote must not be sent to an HLM resolver")

    observation = observation_from_evidence(
        message,
        span,
        observation_id="observation:quoted",
        observation_type="direct_user",
        observation_version=OBSERVATION_VERSION,
        source_id="synthetic:quoted-context",
        source_revision="1",
        resolver=resolver,
        attributed_speaker="third-party:synthetic",
    )

    assert observation is not None
    assert observation.attributed_speaker == "third-party:synthetic"
    assert observation.user_adopted is False
    assert observation.adoption_context is None
    assert observation.observation_type == "quoted_context"
    assert observation.hlm_resolution is None
    assert calls == []
    with pytest.raises(ValueError, match="unadopted quote"):
        replace(observation, observation_type="direct_user")


def test_explicitly_adopted_quote_is_eligible_for_direct_user_resolution():
    message, span = _quoted_evidence()
    observation = observation_from_evidence(
        message,
        span,
        observation_id="observation:adopted-quote",
        observation_type="direct_user",
        observation_version=OBSERVATION_VERSION,
        source_id="synthetic:quoted-context",
        source_revision="1",
        resolver=None,
        attributed_speaker="third-party:synthetic",
        user_adopted=True,
        adoption_context="explicit synthetic personal adoption",
    )

    assert observation is not None
    assert observation.attributed_speaker == "third-party:synthetic"
    assert observation.user_adopted is True
    assert observation.adoption_context == "explicit synthetic personal adoption"
    assert observation.observation_type == "direct_user"
    assert observation.hlm_resolution is None


def test_observation_without_explicit_hlm_never_uses_fixture_resolver():
    from pathlib import Path
    from eidos.ingestion import parse_document
    conversation = parse_document((Path(__file__).parents[1] / "fixtures/m1_synthetic.json").read_bytes())
    span = next(x for x in conversation.evidence_spans if x.evidence_id == "E1")
    message = next(x for x in conversation.messages if x.source_message_id == span.source_message_id)
    observation = observation_from_evidence(message, span, observation_id="uninterpreted",
        observation_type="direct_user", observation_version="current",
        source_id=conversation.provenance.source_id, source_revision=conversation.provenance.source_revision)
    assert observation is not None and observation.hlm_resolution is None
