from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest

from eidos.dataset.contracts import (
    AdjudicationReviewState,
    EvidencePurpose,
    ExpressionType,
    SourceEvidence,
    SourceLocator,
    UnknownReason,
)
from eidos.dataset.labels import MappingAdjudication
from eidos.quality.v05_mapping_eval import (
    MachineMappingCandidate,
    MappingDisposition,
    MappingEvalItem,
    create_mapping_candidate,
    evaluate_mapping_cells,
)


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "evals/fixtures/v05/mapping/mapping-eval-v1.json"
REGISTRY = json.loads((ROOT / "evals/fixtures/ulm-synthetic-v1.json").read_text())


def _verified_span(text: str, example_id: str):
    locator = SourceLocator(
        source_record_id=example_id,
        conversation_group_id=f"group-{example_id}",
        message_id=f"message-{example_id}",
        content_part_id=f"part-{example_id}",
        message_ordinal=0,
        role="user",
        source_time=None,
    )
    return SourceEvidence(
        locator=locator,
        start_offset=0,
        end_offset=len(text),
        source_text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        span_sha256=hashlib.sha256(text.encode()).hexdigest(),
    ).verified_against(text)


def _item(record: dict[str, object], fixture: dict[str, object]) -> MappingEvalItem:
    example_id = str(record["example_id"])
    source_text = str(record["source_text"])
    locator = SourceLocator(
        source_record_id=example_id,
        conversation_group_id=f"group-{example_id}",
        message_id=f"message-{example_id}",
        content_part_id=f"part-{example_id}",
        message_ordinal=0,
        role=str(record["role"]),
        source_time=None,
    )
    span = source_text
    purpose = (
        EvidencePurpose.SUPPORTING
        if record.get("expected_concept_id") is not None
        else EvidencePurpose.CONTEXT_ONLY
    )
    evidence = SourceEvidence(
        locator=locator,
        start_offset=0,
        end_offset=len(span),
        source_text_sha256=hashlib.sha256(source_text.encode()).hexdigest(),
        span_sha256=hashlib.sha256(span.encode()).hexdigest(),
        purpose=purpose,
    ).verified_against(source_text)
    expected = record.get("expected_concept_id")
    reason = (
        UnknownReason(str(record["unknown_reason"]))
        if expected is None else None
    )
    adjudication = MappingAdjudication(
        mapping_adjudication_id=f"adjudication-{example_id}",
        example_id=example_id,
        mapping_judgment_ids=(f"judgment-a-{example_id}", f"judgment-b-{example_id}"),
        adjudicator_id="synthetic-adjudicator",
        review_state=AdjudicationReviewState.RESOLVED,
        source_locator=locator,
        registry_version=str(fixture["registry_version"]),
        guideline_version=str(fixture["guideline_version"]),
        expected_concept_id=str(expected) if expected is not None else None,
        evidence=evidence,
        unknown_reason=reason,
    )
    machine_evidence = SourceEvidence(
        locator=locator,
        start_offset=0,
        end_offset=len(source_text),
        source_text_sha256=hashlib.sha256(source_text.encode()).hexdigest(),
        span_sha256=hashlib.sha256(source_text.encode()).hexdigest(),
        purpose=EvidencePurpose.SUPPORTING,
    ).verified_against(source_text)
    candidate = MachineMappingCandidate(
        candidate_id=f"candidate-{example_id}",
        example_id=example_id,
        concept_id=str(record["candidate_concept_id"]),
        source_locator=locator,
        source_evidence=machine_evidence,
        phrase=source_text,
        locale=str(record["language"]),
        context_evidence=(),
        registry_version=str(fixture["registry_version"]),
        mapper_version="synthetic-fixture-mapper-v1",
        match_type="broad_fallback" if record["candidate_disposition"] == "broad_fallback" else "exact_alias",
        disposition=MappingDisposition(str(record["candidate_disposition"])),
        confidence=0.0 if record["candidate_disposition"] == "broad_fallback" else 1.0,
        rationale="no_supported_match" if record["candidate_disposition"] == "broad_fallback" else "exact_registry_alias",
        matched_alias=None if record["candidate_disposition"] == "broad_fallback" else "synthetic exact alias",
        display_abstained=bool(record["display_abstained"]),
    )
    return MappingEvalItem(
        language=str(record["language"]),
        expression_type=ExpressionType(str(record["expression_type"])),
        adjudication=adjudication,
        candidate=candidate,
    )


class V05MappingEvalTests(unittest.TestCase):
    def test_synthetic_mapping_cell_excludes_unknown_and_reports_abstention(self) -> None:
        fixture = json.loads(FIXTURE.read_text())
        self.assertIs(fixture["synthetic_only"], True)
        items = tuple(_item(record, fixture) for record in fixture["examples"])

        (cell,) = evaluate_mapping_cells(items)

        self.assertEqual(cell.example_count, 3)
        self.assertEqual(cell.source_record_count, 3)
        self.assertEqual(cell.conversation_group_count, 3)
        self.assertEqual(cell.precision_denominator, 2)
        self.assertEqual(cell.correct_top1, 1)
        self.assertEqual(cell.precision, 0.5)
        self.assertLess(cell.wilson_95_lower, cell.precision)
        self.assertGreater(cell.wilson_95_upper, cell.precision)
        self.assertEqual(cell.display_abstentions, 1)
        self.assertAlmostEqual(cell.display_abstention_rate, 1 / 3)
        self.assertAlmostEqual(cell.display_coverage, 2 / 3)

    def test_unknown_only_cell_has_no_precision_denominator(self) -> None:
        fixture = json.loads(FIXTURE.read_text())
        item = _item(fixture["examples"][2], fixture)
        (cell,) = evaluate_mapping_cells((item,))

        self.assertEqual(cell.precision_denominator, 0)
        self.assertIsNone(cell.precision)
        self.assertIsNone(cell.wilson_95_lower)
        self.assertEqual(cell.display_abstentions, 1)

    def test_exact_alias_mapping(self) -> None:
        candidate = create_mapping_candidate(
            example_id="synthetic-exact-1",
            source_text="Enjoys morning walks",
            source_evidence=_verified_span("Enjoys morning walks", "synthetic-exact-1"),
            locale="en",
            registry=REGISTRY,
        )
        self.assertEqual(candidate.concept_id, "synthetic:morning-walk")
        self.assertIs(candidate.disposition, MappingDisposition.SUPPORTED)
        self.assertFalse(candidate.display_abstained)

    def test_token_overlap_precedes_fallback(self) -> None:
        candidate = create_mapping_candidate(
            example_id="synthetic-overlap-1",
            source_text="I enjoy walks sometimes",
            source_evidence=_verified_span("I enjoy walks sometimes", "synthetic-overlap-1"),
            locale="en",
            registry=REGISTRY,
        )

        self.assertEqual(candidate.concept_id, "synthetic:morning-walk")
        self.assertEqual(candidate.match_type, "token_overlap")
        self.assertFalse(candidate.display_abstained)

    def test_unmatched_claim_uses_canonical_fallback_and_abstains_from_display(self) -> None:
        candidate = create_mapping_candidate(
            example_id="synthetic-unmatched-2",
            source_text="Completely unrelated",
            source_evidence=_verified_span("Completely unrelated", "synthetic-unmatched-2"),
            locale="en",
            registry=REGISTRY,
        )

        self.assertEqual(candidate.concept_id, "synthetic:creative-writing")
        self.assertIs(candidate.disposition, MappingDisposition.BROAD_FALLBACK)
        self.assertEqual(candidate.confidence, 0.0)
        self.assertEqual(candidate.rationale, "no_supported_match")
        self.assertTrue(candidate.display_abstained)

    def test_mapping_output_is_not_a_human_judgment(self) -> None:
        candidate = create_mapping_candidate(
            example_id="synthetic-exact-2",
            source_text="Enjoys creative writing",
            source_evidence=_verified_span("Enjoys creative writing", "synthetic-exact-2"),
            locale="en",
            registry=REGISTRY,
        )

        self.assertNotIsInstance(candidate, MappingAdjudication)

    def test_candidate_and_gold_versions_must_match(self) -> None:
        fixture = json.loads(FIXTURE.read_text())
        item = _item(fixture["examples"][0], fixture)
        stale_candidate = MachineMappingCandidate(
            candidate_id="stale-candidate",
            example_id=item.candidate.example_id,
            concept_id=item.candidate.concept_id,
            source_locator=item.candidate.source_locator,
            source_evidence=item.candidate.source_evidence,
            phrase=item.candidate.phrase,
            locale=item.candidate.locale,
            context_evidence=item.candidate.context_evidence,
            mapper_version=item.candidate.mapper_version,
            match_type=item.candidate.match_type,
            registry_version="old-registry-v0",
            disposition=item.candidate.disposition,
            confidence=item.candidate.confidence,
            rationale=item.candidate.rationale,
            matched_alias=item.candidate.matched_alias,
            display_abstained=item.candidate.display_abstained,
        )
        with self.assertRaisesRegex(ValueError, "^MAPPING_EVAL_REGISTRY_MISMATCH$"):
            MappingEvalItem(
                language=item.language,
                expression_type=item.expression_type,
                adjudication=item.adjudication,
                candidate=stale_candidate,
            )


if __name__ == "__main__":
    unittest.main()
