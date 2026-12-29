from __future__ import annotations

from hashlib import sha256

import pytest

from eidos.application.animal_observation_detail import (
    GeneratedAnimalDetail,
    GeneratedDetailClaim,
    AnimalObservationDetailService,
    DetailEvidence,
)


def _evidence(value: str = "synthetic detail evidence") -> DetailEvidence:
    return DetailEvidence(
        evidence_id="synthetic-evidence:1",
        source_role="user",
        exact_text=value,
        text_sha256=sha256(value.encode("utf-8")).hexdigest(),
    )


class Generator:
    def __init__(self) -> None:
        self.calls = 0

    def generate(self, request) -> GeneratedAnimalDetail:
        self.calls += 1
        assert request.axis_id == "preferences"
        assert len(request.evidence) <= 5
        return GeneratedAnimalDetail((GeneratedDetailClaim(
            "One cited local detail.", (request.evidence[0].evidence_id,),
        ),))


def _request(evidence: tuple[DetailEvidence, ...], generator):
    return {
        "tenant_id": "synthetic-tenant",
        "selection_generation": 4,
        "snapshot_id": "snapshot:synthetic",
        "axis_id": "preferences",
        "animal": "Cat",
        "perspective": "choice",
        "expansion_topic": "preferences",
        "start_utc": "2026-01-01T00:00:00+00:00",
        "end_utc": "2026-01-02T00:00:00+00:00",
        "uncertainty": "bounded_period",
        "evidence": evidence,
        "fallback_summary": "One current observation.",
        "generator": generator,
    }


def test_insufficient_evidence_skips_local_generation():
    generator = Generator()
    result = AnimalObservationDetailService().detail(**_request((), generator))
    assert result.status == "insufficient_evidence"
    assert result.summary == "One current observation."
    assert result.claims == ()
    assert result.evidence_ids == ()
    assert generator.calls == 0


def test_detail_uses_explicit_fallback_without_a_local_generator():
    result = AnimalObservationDetailService().detail(
        **_request((_evidence(),), None),
    )
    assert result.status == "fallback"
    assert result.summary == "One current observation."
    assert result.claims == ()
    assert result.evidence_ids == ("synthetic-evidence:1",)


def test_explicit_detail_is_deduplicated_for_same_current_evidence():
    generator = Generator()
    service = AnimalObservationDetailService()
    arguments = _request((_evidence(),), generator)
    first = service.detail(**arguments)
    replay = service.detail(**arguments)
    assert first == replay
    assert first.status == "generated"
    assert first.evidence_ids == ("synthetic-evidence:1",)
    assert first.claims[0].evidence_ids == ("synthetic-evidence:1",)
    assert generator.calls == 1


def test_generation_failure_falls_back_without_retry():
    class BrokenGenerator:
        calls = 0

        def generate(self, _request) -> str:
            self.calls += 1
            raise RuntimeError("synthetic local generation failure")

    generator = BrokenGenerator()
    service = AnimalObservationDetailService()
    arguments = _request((_evidence(),), generator)
    result = service.detail(**arguments)
    replay = service.detail(**arguments)
    assert result.status == "fallback"
    assert result.summary == "One current observation."
    assert result.claims == ()
    assert result == replay
    assert generator.calls == 1


def test_invalid_or_non_user_evidence_fails_closed():
    generator = Generator()
    invalid = DetailEvidence("id", "assistant", "text", sha256(b"text").hexdigest())
    with pytest.raises(ValueError, match="verified direct user text"):
        AnimalObservationDetailService().detail(**_request((invalid,), generator))
    assert generator.calls == 0


def test_deletion_invalidates_only_affected_tenant_detail_cache():
    generator=Generator()
    service=AnimalObservationDetailService()
    first=_request((_evidence(),),generator)
    second={**first,"tenant_id":"other-synthetic-tenant"}
    assert service.detail(**first).status=="generated"
    assert service.detail(**second).status=="generated"
    service.invalidate_tenant(first["tenant_id"])
    assert service.detail(**second).status=="generated"
    assert generator.calls==2
    assert service.detail(**first).status=="generated"
    assert generator.calls==3
