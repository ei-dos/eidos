from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import unittest

from eidos.dataset.contracts import (
    AdjudicationReviewState,
    AnnotationReviewState,
    EvidencePurpose,
    ExpressionType,
    SourceEvidence,
    SourceLocator,
    UnknownReason,
)
from eidos.dataset.labels import (
    Adjudication,
    HumanAnnotation,
    MappingAdjudication,
    MappingJudgment,
)
from eidos.dataset.chunking import chunk_source_record
from eidos.dataset.sources import SourceMessage, SourceRecord
from eidos.quality.v05_mapping_eval import (
    GROUP_SPLIT_VERSION,
    MachineMappingCandidate,
    MappingDisposition,
    MappingEvalItem,
    MAPPER_VERSION,
    DatasetSplit,
    assign_group_splits,
    create_mapping_candidate,
    evaluate_explicit_mapping_cells,
    evaluate_held_out_mapping_cells,
)


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "evals/fixtures/v05/mapping/mapping-eval-v1.json"
REGISTRY = json.loads((ROOT / "evals/fixtures/ulm-synthetic-v1.json").read_text())


def _source_input(text: str, example_id: str, locale: str = "en"):
    message = SourceMessage(
        message_id=f"message-{example_id}",
        content_part_id=f"part-{example_id}",
        message_ordinal=0,
        role="user",
        locale=locale,
        source_time=None,
        text=text,
    )
    record = SourceRecord(
        source_record_id=example_id,
        conversation_group_id=f"group-{example_id}",
        messages=(message,),
    )
    return record, chunk_source_record(record, len)[0]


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
    expression_evidence = SourceEvidence(
        locator=locator,
        start_offset=0,
        end_offset=len(source_text),
        source_text_sha256=hashlib.sha256(source_text.encode()).hexdigest(),
        span_sha256=hashlib.sha256(source_text.encode()).hexdigest(),
        purpose=EvidencePurpose.SUPPORTING,
    ).verified_against(source_text)
    expression_type = ExpressionType(str(record["expression_type"]))
    annotations = tuple(
        HumanAnnotation(
            annotation_id=f"annotation-{reviewer}-{example_id}",
            example_id=example_id,
            annotator_id=f"synthetic-expression-annotator-{reviewer}",
            protocol_version=str(fixture["annotation_schema_version"]),
            review_state=AnnotationReviewState.SUBMITTED,
            source_locator=locator,
            expression_type=expression_type,
            evidence=expression_evidence,
        )
        for reviewer in ("a", "b")
    )
    expression_adjudication = Adjudication(
        adjudication_id=f"expression-adjudication-{example_id}",
        example_id=example_id,
        annotation_ids=(annotations[0].annotation_id, annotations[1].annotation_id),
        adjudicator_id="synthetic-expression-adjudicator",
        protocol_version=str(fixture["annotation_schema_version"]),
        review_state=AdjudicationReviewState.RESOLVED,
        source_locator=locator,
        expression_type=expression_type,
        evidence=expression_evidence,
    )
    judgments = tuple(
        MappingJudgment(
            mapping_judgment_id=f"judgment-{reviewer}-{example_id}",
            example_id=example_id,
            annotator_id=f"synthetic-annotator-{reviewer}",
            review_state=AnnotationReviewState.SUBMITTED,
            source_locator=locator,
            registry_version=str(fixture["registry_version"]),
            guideline_version=str(fixture["guideline_version"]),
            expected_concept_id=str(expected) if expected is not None else None,
            evidence=evidence,
            unknown_reason=reason,
        )
        for reviewer in ("a", "b")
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
        lexical_overlap_score=0.0 if record["candidate_disposition"] == "broad_fallback" else 1.0,
        rationale="no_supported_match" if record["candidate_disposition"] == "broad_fallback" else "exact_registry_alias",
        coverage_gap_reason="no_lexical_support" if record["candidate_disposition"] == "broad_fallback" else None,
        matched_alias=None if record["candidate_disposition"] == "broad_fallback" else "synthetic exact alias",
        display_abstained=bool(record["display_abstained"]),
    )
    return MappingEvalItem(
        language=str(record["language"]),
        expression_type=expression_type,
        annotations=annotations,
        expression_adjudication=expression_adjudication,
        judgments=judgments,
        adjudication=adjudication,
        candidate=candidate,
    )


class V05MappingEvalTests(unittest.TestCase):
    def test_group_split_is_deterministic_deduplicated_and_versioned(self) -> None:
        groups = ("synthetic-group-a", "synthetic-group-b", "synthetic-group-a")

        first = assign_group_splits(
            groups,
            seed="synthetic-seed-v1",
            held_out_fraction=0.20,
        )
        replay = assign_group_splits(
            tuple(reversed(groups)),
            seed="synthetic-seed-v1",
            held_out_fraction=0.20,
        )

        self.assertEqual(first, replay)
        self.assertEqual(first.split_version, "group-hash-sha256-v1")
        self.assertEqual(first.split_version, GROUP_SPLIT_VERSION)
        self.assertEqual(first.held_out_fraction, 0.20)
        self.assertEqual(len(first.assignments), 2)
        self.assertTrue(all(
            assignment.split in {DatasetSplit.TRAIN, DatasetSplit.HELD_OUT}
            and assignment.split_version == GROUP_SPLIT_VERSION
            for assignment in first.assignments
        ))
        self.assertEqual(
            {assignment.conversation_group_id for assignment in first.assignments},
            {"synthetic-group-a", "synthetic-group-b"},
        )
        with self.assertRaises(TypeError):
            assign_group_splits(groups)  # type: ignore[call-arg]

    def test_group_split_rejects_missing_seed_fraction_and_bad_ids(self) -> None:
        with self.assertRaisesRegex(ValueError, "^GROUP_SPLIT_SEED_REQUIRED$"):
            assign_group_splits(("synthetic-group-a",), seed="", held_out_fraction=0.2)
        with self.assertRaisesRegex(ValueError, "^GROUP_SPLIT_FRACTION_INVALID$"):
            assign_group_splits(("synthetic-group-a",), seed="seed", held_out_fraction=1.0)
        with self.assertRaisesRegex(ValueError, "^GROUP_SPLIT_IDS_INVALID$"):
            assign_group_splits(("",), seed="seed", held_out_fraction=0.2)

    def test_synthetic_mapping_cell_excludes_unknown_and_reports_abstention(self) -> None:
        fixture = json.loads(FIXTURE.read_text())
        self.assertIs(fixture["synthetic_only"], True)
        self.assertEqual(
            fixture["evaluation_scope"],
            "illustrative_synthetic_only_not_human_gate_evidence",
        )
        self.assertEqual(fixture["annotation_schema_version"], "v05-annotation-v3")
        items = tuple(_item(record, fixture) for record in fixture["examples"])

        (cell,) = evaluate_explicit_mapping_cells(items, registry=REGISTRY)

        self.assertEqual(cell.example_count, 3)
        self.assertEqual(cell.registry_version, "ulm-synthetic-v1")
        self.assertEqual(cell.guideline_version, "mapping-guideline-v1")
        self.assertEqual(cell.mapper_version, "synthetic-fixture-mapper-v1")
        self.assertEqual(cell.source_record_count, 3)
        self.assertEqual(cell.conversation_group_count, 3)
        self.assertEqual(cell.precision_denominator, 2)
        self.assertEqual(cell.correct_top1, 1)
        self.assertEqual(cell.precision, 0.5)
        self.assertLess(cell.wilson_95_lower, cell.precision)
        self.assertGreater(cell.wilson_95_upper, cell.precision)
        self.assertEqual(cell.display_abstentions, 3)
        self.assertEqual(cell.display_abstention_rate, 1.0)
        self.assertEqual(cell.display_coverage, 0.0)

    def test_held_out_evaluator_accepts_held_out_and_rejects_train_or_missing_groups(self) -> None:
        fixture = json.loads(FIXTURE.read_text())
        items = tuple(_item(record, fixture) for record in fixture["examples"])
        group_ids = tuple(
            item.adjudication.source_locator.conversation_group_id for item in items
        )
        plan = assign_group_splits(
            group_ids,
            seed="test-seed-0",
            held_out_fraction=0.5,
        )
        assignment_by_group = {
            item.conversation_group_id: item.split for item in plan.assignments
        }
        held_out = tuple(
            item for item in items
            if assignment_by_group[item.adjudication.source_locator.conversation_group_id].value == "held_out"
        )
        train = next(
            item for item in items
            if assignment_by_group[item.adjudication.source_locator.conversation_group_id].value == "train"
        )
        result = evaluate_held_out_mapping_cells(held_out, plan, registry=REGISTRY)
        self.assertEqual(sum(cell.example_count for cell in result), len(held_out))

        with self.assertRaisesRegex(ValueError, "^MAPPING_EVAL_GROUP_NOT_HELD_OUT$"):
            evaluate_held_out_mapping_cells((train,), plan, registry=REGISTRY)

        omitted_group = train.adjudication.source_locator.conversation_group_id
        incomplete_plan = assign_group_splits(
            tuple(group_id for group_id in group_ids if group_id != omitted_group),
            seed="test-seed-0",
            held_out_fraction=0.5,
        )
        with self.assertRaisesRegex(ValueError, "^MAPPING_EVAL_SPLIT_GROUP_MISSING$"):
            evaluate_held_out_mapping_cells((train,), incomplete_plan, registry=REGISTRY)

    def test_unknown_only_cell_has_no_precision_denominator(self) -> None:
        fixture = json.loads(FIXTURE.read_text())
        item = _item(fixture["examples"][2], fixture)
        (cell,) = evaluate_explicit_mapping_cells((item,), registry=REGISTRY)

        self.assertEqual(cell.precision_denominator, 0)
        self.assertIsNone(cell.precision)
        self.assertIsNone(cell.wilson_95_lower)
        self.assertEqual(cell.display_abstentions, 1)

    def test_exact_alias_mapping(self) -> None:
        candidate = create_mapping_candidate(
            example_id="synthetic-exact-1",
            source_record=_source_input("Enjoys morning walks", "synthetic-exact-1")[0],
            source_chunk=_source_input("Enjoys morning walks", "synthetic-exact-1")[1],
            registry=REGISTRY,
        )
        self.assertEqual(candidate.concept_id, "synthetic:morning-walk")
        self.assertIs(candidate.disposition, MappingDisposition.SUPPORTED)
        self.assertTrue(candidate.display_abstained)
        with self.assertRaisesRegex(ValueError, "^MAPPING_CANDIDATE_DISPLAY_NOT_SUPPORTED$"):
            replace(candidate, display_abstained=False)

    def test_exact_alias_wins_equal_token_score(self) -> None:
        registry = {
            "registry_version": "test-registry-v1",
            "concepts": [
                {"concept_id": "synthetic:reordered", "aliases": ["walks morning enjoys"]},
                {"concept_id": "synthetic:exact", "aliases": ["Enjoys morning walks"]},
            ],
        }
        record, chunk = _source_input("Enjoys morning walks", "exact-priority-1")
        candidate = create_mapping_candidate(
            example_id="exact-priority-1", source_record=record,
            source_chunk=chunk, registry=registry,
        )

        self.assertEqual(candidate.concept_id, "synthetic:exact")
        self.assertEqual(candidate.match_type, "exact_alias")
        self.assertIsNone(candidate.coverage_gap_reason)
        self.assertTrue(candidate.display_abstained)

    def test_token_overlap_precedes_fallback(self) -> None:
        candidate = create_mapping_candidate(
            example_id="synthetic-overlap-1",
            source_record=_source_input("I enjoy walks sometimes", "synthetic-overlap-1")[0],
            source_chunk=_source_input("I enjoy walks sometimes", "synthetic-overlap-1")[1],
            registry=REGISTRY,
        )

        self.assertEqual(candidate.concept_id, "synthetic:morning-walk")
        self.assertEqual(candidate.match_type, "token_overlap")
        self.assertGreater(candidate.lexical_overlap_score, 0)
        self.assertEqual(candidate.coverage_gap_reason, "support_unvalidated")
        self.assertIs(candidate.disposition, MappingDisposition.UNVALIDATED)
        self.assertTrue(candidate.display_abstained)
        with self.assertRaisesRegex(ValueError, "^MAPPING_CANDIDATE_COVERAGE_GAP_REQUIRED$"):
            replace(candidate, coverage_gap_reason=None)
        with self.assertRaisesRegex(ValueError, "^MAPPING_CANDIDATE_TOKEN_OVERLAP_NOT_UNVALIDATED$"):
            replace(
                candidate,
                disposition=MappingDisposition.SUPPORTED,
                coverage_gap_reason=None,
            )

    def test_unmatched_claim_uses_canonical_fallback_and_abstains_from_display(self) -> None:
        candidate = create_mapping_candidate(
            example_id="synthetic-unmatched-2",
            source_record=_source_input("Completely unrelated", "synthetic-unmatched-2")[0],
            source_chunk=_source_input("Completely unrelated", "synthetic-unmatched-2")[1],
            registry=REGISTRY,
        )

        self.assertEqual(candidate.concept_id, "synthetic:creative-writing")
        self.assertIs(candidate.disposition, MappingDisposition.BROAD_FALLBACK)
        self.assertEqual(candidate.lexical_overlap_score, 0.0)
        self.assertEqual(candidate.rationale, "no_supported_match")
        self.assertEqual(candidate.coverage_gap_reason, "no_lexical_support")
        self.assertTrue(candidate.display_abstained)

    def test_mapping_version_is_checked_against_the_implemented_ranker(self) -> None:
        record, chunk = _source_input("Enjoys morning walks", "versioned-mapper-1")
        candidate = create_mapping_candidate(
            example_id="versioned-mapper-1", source_record=record,
            source_chunk=chunk, registry=REGISTRY,
        )
        self.assertEqual(candidate.mapper_version, MAPPER_VERSION)
        with self.assertRaisesRegex(ValueError, "^MAPPER_VERSION_UNSUPPORTED$"):
            create_mapping_candidate(
                example_id="versioned-mapper-1", source_record=record,
                source_chunk=chunk, registry=REGISTRY,
                mapper_version="synthetic-registry-mapper-v1",
            )

    def test_equal_top_candidates_use_stable_tie_break_and_record_gap(self) -> None:
        registry = {
            "registry_version": "test-registry-v1",
            "concepts": [
                {"concept_id": "synthetic:zeta", "aliases": ["enjoy walks"]},
                {"concept_id": "synthetic:alpha", "aliases": ["enjoy walks"]},
            ],
        }
        source_record, source_chunk = _source_input("enjoy walks", "tie-1")
        first = create_mapping_candidate(
            example_id="tie-1", source_record=source_record, source_chunk=source_chunk,
            registry=registry,
        )
        replay = create_mapping_candidate(
            example_id="tie-1", source_record=source_record, source_chunk=source_chunk,
            registry={**registry, "concepts": list(reversed(registry["concepts"]))},
        )

        self.assertEqual(first, replay)
        self.assertEqual(first.concept_id, "synthetic:alpha")
        self.assertEqual(first.coverage_gap_reason, "ambiguous_top_candidate")
        self.assertIs(first.disposition, MappingDisposition.UNVALIDATED)
        self.assertEqual(first.rationale, "deterministic_tie_break_after_equal_rank")
        self.assertTrue(first.display_abstained)

    def test_candidate_preserves_speaker_and_known_or_unknown_source_time(self) -> None:
        for source_time in ("2026-11-27T09:30:00+09:00", None):
            with self.subTest(source_time=source_time):
                message = SourceMessage(
                    message_id="time-message", content_part_id="time-part",
                    message_ordinal=0, role="user", locale="en",
                    source_time=source_time, text="Enjoys morning walks",
                )
                record = SourceRecord(
                    source_record_id=f"time-record-{source_time}",
                    conversation_group_id=f"time-group-{source_time}",
                    messages=(message,),
                )
                chunk = chunk_source_record(record, len)[0]
                candidate = create_mapping_candidate(
                    example_id=f"time-example-{source_time}", source_record=record,
                    source_chunk=chunk, registry=REGISTRY,
                )

                self.assertEqual(candidate.source_locator.role, "user")
                self.assertEqual(candidate.source_locator.source_time, source_time)
                self.assertEqual(
                    candidate.source_evidence.evidence.locator,
                    candidate.source_locator,
                )

    def test_mapping_output_is_not_a_human_judgment(self) -> None:
        candidate = create_mapping_candidate(
            example_id="synthetic-exact-2",
            source_record=_source_input("Enjoys creative writing", "synthetic-exact-2")[0],
            source_chunk=_source_input("Enjoys creative writing", "synthetic-exact-2")[1],
            registry=REGISTRY,
        )

        self.assertNotIsInstance(candidate, MappingAdjudication)

    def test_eval_requires_two_distinct_submitted_judgments(self) -> None:
        fixture = json.loads(FIXTURE.read_text())
        item = _item(fixture["examples"][0], fixture)
        same_annotator = (
            item.judgments[0],
            replace(item.judgments[1], annotator_id=item.judgments[0].annotator_id),
        )
        with self.assertRaisesRegex(ValueError, "^MAPPING_ADJUDICATION_REVIEW_MISMATCH$"):
            replace(item, judgments=same_annotator)

        wrong_reference = (
            item.judgments[0],
            replace(item.judgments[1], mapping_judgment_id="unreferenced-judgment"),
        )
        with self.assertRaisesRegex(ValueError, "^MAPPING_ADJUDICATION_REVIEW_MISMATCH$"):
            replace(item, judgments=wrong_reference)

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
            lexical_overlap_score=item.candidate.lexical_overlap_score,
            rationale=item.candidate.rationale,
            coverage_gap_reason=item.candidate.coverage_gap_reason,
            matched_alias=item.candidate.matched_alias,
            display_abstained=item.candidate.display_abstained,
        )
        with self.assertRaisesRegex(ValueError, "^MAPPING_EVAL_REGISTRY_MISMATCH$"):
            MappingEvalItem(
                language=item.language,
                expression_type=item.expression_type,
                annotations=item.annotations,
                expression_adjudication=item.expression_adjudication,
                judgments=item.judgments,
                adjudication=item.adjudication,
                candidate=stale_candidate,
            )

    def test_expression_type_is_bound_to_independent_human_adjudication(self) -> None:
        fixture = json.loads(FIXTURE.read_text())
        item = _item(fixture["examples"][0], fixture)

        with self.assertRaisesRegex(ValueError, "^MAPPING_EVAL_EXPRESSION_LABEL_MISMATCH$"):
            replace(item, expression_type=ExpressionType.FACT)

        with self.assertRaisesRegex(ValueError, "^MAPPING_EVAL_ANNOTATIONS_REQUIRED$"):
            replace(item, annotations=())

    def test_evaluator_rejects_gold_and_candidate_ids_outside_pinned_registry(self) -> None:
        fixture = json.loads(FIXTURE.read_text())
        item = _item(fixture["examples"][0], fixture)
        unknown_gold = replace(
            item,
            adjudication=replace(item.adjudication, expected_concept_id="synthetic:invented"),
        )
        with self.assertRaisesRegex(ValueError, "^MAPPING_EVAL_GOLD_CONCEPT_UNKNOWN$"):
            evaluate_explicit_mapping_cells((unknown_gold,), registry=REGISTRY)

        unknown_prediction = replace(
            item,
            candidate=replace(item.candidate, concept_id="synthetic:invented"),
        )
        with self.assertRaisesRegex(ValueError, "^MAPPING_EVAL_CANDIDATE_CONCEPT_UNKNOWN$"):
            evaluate_explicit_mapping_cells((unknown_prediction,), registry=REGISTRY)

        stale_registry = {**REGISTRY, "registry_version": "ulm-synthetic-old"}
        with self.assertRaisesRegex(ValueError, "^MAPPING_EVAL_REGISTRY_MISMATCH$"):
            evaluate_explicit_mapping_cells((item,), registry=stale_registry)

    def test_language_stratum_must_match_source_locale(self) -> None:
        fixture = json.loads(FIXTURE.read_text())
        item = _item(fixture["examples"][0], fixture)
        with self.assertRaisesRegex(ValueError, "^MAPPING_EVAL_LANGUAGE_LOCALE_MISMATCH$"):
            replace(item, language="ko")

    def test_metric_run_rejects_mixed_guideline_or_mapper_versions(self) -> None:
        fixture = json.loads(FIXTURE.read_text())
        item = _item(fixture["examples"][0], fixture)
        different_example = _item(fixture["examples"][1], fixture)
        mixed = replace(
            different_example,
            candidate=replace(different_example.candidate, mapper_version="different-mapper-v2"),
        )
        with self.assertRaisesRegex(ValueError, "^MAPPING_EVAL_RUN_VERSION_MISMATCH$"):
            evaluate_explicit_mapping_cells((item, mixed), registry=REGISTRY)


if __name__ == "__main__":
    unittest.main()
