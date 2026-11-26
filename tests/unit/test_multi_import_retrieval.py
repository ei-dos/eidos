from __future__ import annotations

from datetime import datetime, timezone
import unittest

from eidos.retrieval.multi_import import (
    MultiImportSelectionContext,
    answer_selected_imports,
)


NOW = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
EVIDENCE_TEXT = "I enjoy morning walks."


def projected_observation(
    import_id: str,
    claim: str = "Enjoys morning walks",
    *,
    time: dict | None = None,
    confidence: float | None = None,
    text: str = EVIDENCE_TEXT,
    record_key: str | None = None,
) -> dict:
    suffix = record_key or import_id
    candidate_id = f"candidate-{suffix}"
    message_id = f"message-{suffix}"
    part_id = f"part-{suffix}"
    return {
        "user_id": "synthetic-tenant",
        "source_import_id": import_id,
        "observation": {
            "id": candidate_id,
            "dimension_id": "preferences",
            "claim": claim,
            "confidence": confidence,
            "candidate_status": "evidence_validated",
        },
        "mapping": {
            "observation_id": candidate_id,
            "status": "mapped",
            "concept_id": "synthetic:morning-walk",
            "mapping_confidence": 1.0,
        },
        "source_message": {
            "message_id": message_id,
            "source_message_id": f"source-{message_id}",
            "role": "user",
            "time": time or {"kind": "unknown", "value": None},
        },
        "evidence": [{
            "evidence_span_id": f"evidence-{suffix}",
            "message_id": message_id,
            "content_part_id": part_id,
            "start_offset": 0,
            "end_offset": len(text),
            "offset_unit": "unicode_code_point",
            "observation_candidate_id": candidate_id,
            "source_import_id": import_id,
            "exact_text": text,
            "validation_status": "valid",
            "attribution_status": "direct_evidence",
            "attribution_reason": "USER_AUTHORED_SPAN",
            "label_verification": "verified",
        }],
    }


def original_source_message(
    import_id: str,
    *,
    text: str = EVIDENCE_TEXT,
    record_key: str | None = None,
) -> dict:
    message_id = f"message-{record_key or import_id}"
    return {
        "user_id": "synthetic-tenant",
        "source_import_id": import_id,
        "message_id": message_id,
        "source_message_id": f"source-{message_id}",
        "role": "user",
        "content_parts": [{
            "content_part_id": f"part-{record_key or import_id}",
            "type": "text",
            "text": text,
        }],
    }


class FakeCandidateRepository:
    def __init__(self, records: list[dict]) -> None:
        self.records = records

    def list_candidate_exploration_records_for_import(
        self, user_id: str, source_import_id: str
    ) -> list[dict]:
        return [
            record for record in self.records
            if record["candidate"]["user_id"] == user_id
            and record["candidate"]["source_import_id"] == source_import_id
        ]


def candidate_repository(value: dict, originals: list[dict]) -> FakeCandidateRepository:
    original_by_id = {item["message_id"]: item for item in originals}
    records = []
    for projected in value["observations"]:
        observation = projected["observation"]
        projected_message = projected["source_message"]
        original = original_by_id.get(projected_message["message_id"])
        if original is None:
            continue
        source_time = projected_message["time"]
        event_time = (
            {"kind": "instant", "start": source_time["value"], "end": None,
             "precision": source_time.get("precision")}
            if source_time.get("kind") == "known"
            else {"kind": "unknown", "start": None, "end": None}
        )
        records.append({
            "candidate": {
                "observation_candidate_id": observation["id"],
                "user_id": projected["user_id"],
                "source_import_id": projected["source_import_id"],
                "dimension_id": observation["dimension_id"],
                "claim": observation["claim"],
                "confidence": observation["confidence"],
                "candidate_status": observation["candidate_status"],
            },
            "evidence_spans": [
                {key: span.get(key) for key in (
                    "evidence_span_id", "observation_candidate_id", "source_import_id",
                    "message_id", "content_part_id", "start_offset", "end_offset",
                    "validation_status", "attribution_status", "attribution_reason",
                    "label_verification",
                )}
                for span in projected["evidence"]
            ],
            "source_messages": [{**original, "event_time": event_time}],
        })
    return FakeCandidateRepository(records)


def source_import(
    import_id: str,
    *,
    status: str = "completed",
    retention_due_at: str = "2027-01-01T00:00:00Z",
    consent_status: str = "verified",
    user_id: str | None = None,
) -> dict:
    result = {
        "source_import_id": import_id,
        "status": status,
        "consent_status": consent_status,
        "retention_due_at": retention_due_at,
    }
    if user_id is not None:
        result["user_id"] = user_id
    return result


def snapshot(
    selected_ids: list[str],
    observations: list[dict],
    *,
    selection_version: int = 3,
    snapshot_version: int = 9,
) -> dict:
    return {
        "status": "ready" if observations else "empty",
        "observations": observations,
        "conflicts": [],
        "lineage": {
            "selection_version": selection_version,
            "snapshot_version": snapshot_version,
            "snapshot_at": "2026-11-26T12:00:00Z",
            "selected_source_import_ids": selected_ids,
            "included_source_import_ids": selected_ids,
            "excluded_source_imports": [],
        },
    }


def context(
    selected_ids: tuple[str, ...],
    *,
    source_imports: dict[str, dict] | None = None,
    selection_version: int = 3,
    snapshot_version: int = 9,
    snapshot_selection_version: int = 3,
    snapshot_status: str = "completed",
) -> MultiImportSelectionContext:
    return MultiImportSelectionContext(
        tenant_id="synthetic-tenant",
        selected_source_import_ids=selected_ids,
        selection_version=selection_version,
        snapshot_version=snapshot_version,
        snapshot_selection_version=snapshot_selection_version,
        snapshot_status=snapshot_status,
        source_imports=source_imports or {
            import_id: source_import(import_id) for import_id in selected_ids
        },
    )


class MultiImportRetrievalTests(unittest.TestCase):
    def test_answers_from_selected_imports_with_exact_lineage_and_uncertainty(self) -> None:
        selected = ("import-a", "import-b")
        value = snapshot(
            list(selected),
            [
                projected_observation("import-a"),
                projected_observation(
                    "import-b",
                    claim="Writes short stories",
                    text="I write short stories.",
                    record_key="b-writing",
                ),
                projected_observation(
                    "import-b",
                    time={"kind": "known", "value": "2026-05-01T09:00:00Z", "precision": "minute"},
                    confidence=0.7,
                    record_key="b-walk",
                ),
                projected_observation("unselected-import"),
            ],
        )

        result = answer_selected_imports(
            "What do I enjoy about morning walks?",
            context(selected),
            value,
            candidate_repository(value, [
                original_source_message("import-a"),
                original_source_message("import-b", text="I write short stories.", record_key="b-writing"),
                original_source_message("import-b", record_key="b-walk"),
            ]),
            now=NOW,
        )

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["answer"], "Enjoys morning walks")
        self.assertEqual(result["selection_version"], 3)
        self.assertEqual(result["snapshot_version"], 9)
        self.assertEqual(result["snapshot_selection_version"], 3)
        self.assertEqual(result["source_import_ids"], ["import-a", "import-b"])
        self.assertEqual(
            [item["source_import_id"] for item in result["evidence"]],
            ["import-a", "import-b"],
        )
        self.assertEqual(
            [item["evidence_span_id"] for item in result["evidence"]],
            ["evidence-import-a", "evidence-b-walk"],
        )
        self.assertEqual(
            [item["exact_text"] for item in result["evidence"]],
            [EVIDENCE_TEXT, EVIDENCE_TEXT],
        )
        self.assertEqual(
            [item["event_time"] for item in result["evidence"]],
            [
                {"kind": "unknown", "start": None, "end": None},
                {
                    "kind": "instant",
                    "start": "2026-05-01T09:00:00Z",
                    "end": None,
                    "precision": "minute",
                },
            ],
        )
        self.assertEqual(
            [item["time_uncertainty"] for item in result["evidence"]],
            [
                {"kind": "unknown", "precision": None},
                {"kind": "instant", "precision": "minute"},
            ],
        )
        self.assertEqual([item["observation_confidence"] for item in result["evidence"]], [None, 0.7])
        self.assertEqual(
            [item["message_id"] for item in result["evidence"]],
            ["message-import-a", "message-b-walk"],
        )
        self.assertEqual(
            [item["source_message_id"] for item in result["evidence"]],
            ["source-message-import-a", "source-message-b-walk"],
        )
        self.assertEqual(
            [(item["start_offset"], item["end_offset"]) for item in result["evidence"]],
            [(0, len(EVIDENCE_TEXT)), (0, len(EVIDENCE_TEXT))],
        )

    def test_expired_and_deleted_imports_are_fenced_before_search(self) -> None:
        selected = ("active", "expired", "pending-delete", "deleted", "other-tenant")
        lifecycles = {
            "active": source_import("active"),
            "expired": source_import("expired", retention_due_at="2026-11-26T12:00:00Z"),
            "pending-delete": source_import("pending-delete", status="deletion_pending"),
            "deleted": source_import("deleted", status="deleted"),
            "other-tenant": source_import("other-tenant", user_id="different-tenant"),
        }
        value = snapshot(
            list(selected),
            [projected_observation(import_id) for import_id in selected],
        )

        result = answer_selected_imports(
            "What do I enjoy about morning walks?",
            context(selected, source_imports=lifecycles),
            value,
            candidate_repository(value, [original_source_message(import_id) for import_id in selected]),
            now=NOW,
        )

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["source_import_ids"], ["active"])
        self.assertEqual([item["source_import_id"] for item in result["evidence"]], ["active"])

    def test_empty_unsupported_and_unknown_time_requests_abstain(self) -> None:
        selected = ("import-a",)
        value = snapshot(list(selected), [projected_observation("import-a")])
        current = context(selected)

        originals = [original_source_message("import-a")]
        repository = candidate_repository(value, originals)
        unsupported = answer_selected_imports("Tell me about kayaking.", current, value, repository, now=NOW)
        unknown_time = answer_selected_imports("When do I enjoy morning walks?", current, value, repository, now=NOW)
        empty = answer_selected_imports(
            "What do I enjoy about morning walks?",
            context(()),
            snapshot([], []),
            FakeCandidateRepository([]),
            now=NOW,
        )

        self.assertEqual(unsupported["reason"], "unsupported_or_no_matching_evidence")
        self.assertEqual(unknown_time["reason"], "unknown_time")
        self.assertEqual(empty["reason"], "unsupported_or_no_matching_evidence")
        for result in (unsupported, unknown_time, empty):
            self.assertEqual(result["status"], "abstained")
            self.assertIsNone(result["answer"])
            self.assertEqual(result["evidence"], [])

    def test_conflicting_claims_abstain_without_selecting_a_winner(self) -> None:
        selected = ("import-a", "import-b")
        value = snapshot(
            list(selected),
            [
                projected_observation("import-a", "Enjoys morning walks"),
                projected_observation("import-b", "Avoids morning walks"),
            ],
        )

        result = answer_selected_imports(
            "morning walks",
            context(selected),
            value,
            candidate_repository(value, [original_source_message(import_id) for import_id in selected]),
            now=NOW,
        )

        self.assertEqual((result["status"], result["reason"]), ("abstained", "conflicting_evidence"))
        self.assertIsNone(result["answer"])
        self.assertEqual(result["evidence"], [])

    def test_outdated_or_pending_snapshot_is_never_presented_as_current(self) -> None:
        selected = ("import-a",)
        value = snapshot(list(selected), [projected_observation("import-a")])
        outdated = context(selected, snapshot_selection_version=2)
        updating = context(selected, snapshot_status="updating")
        failed = context(selected, snapshot_status="failed")
        mismatched_selection = snapshot(["different-import"], [projected_observation("different-import")])
        old_selection_lineage = snapshot(
            list(selected), [projected_observation("import-a")], selection_version=2
        )
        old_snapshot_lineage = snapshot(
            list(selected), [projected_observation("import-a")], snapshot_version=8
        )

        results = [
            answer_selected_imports("morning walks", outdated, value, FakeCandidateRepository([]), now=NOW),
            answer_selected_imports("morning walks", updating, value, FakeCandidateRepository([]), now=NOW),
            answer_selected_imports("morning walks", failed, value, FakeCandidateRepository([]), now=NOW),
            answer_selected_imports("morning walks", context(selected), mismatched_selection, FakeCandidateRepository([]), now=NOW),
            answer_selected_imports("morning walks", context(selected), old_selection_lineage, FakeCandidateRepository([]), now=NOW),
            answer_selected_imports("morning walks", context(selected), old_snapshot_lineage, FakeCandidateRepository([]), now=NOW),
        ]

        for result in results:
            self.assertEqual((result["status"], result["reason"]), ("abstained", "snapshot_not_current"))
            self.assertIsNone(result["answer"])
            self.assertEqual(result["evidence"], [])

    def test_quarantined_candidate_and_altered_quote_fail_closed(self) -> None:
        selected = ("import-a",)
        original = original_source_message("import-a")
        quarantined = snapshot(list(selected), [projected_observation("import-a")])
        quarantined["observations"][0]["observation"]["candidate_status"] = "quarantined"
        result = answer_selected_imports(
            "What do I enjoy about morning walks?",
            context(selected),
            quarantined,
            candidate_repository(quarantined, [original]),
            now=NOW,
        )
        self.assertEqual(result["status"], "abstained")
        self.assertIsNone(result["answer"])
        self.assertEqual(result["evidence"], [])

    def test_altered_snapshot_quote_cannot_replace_canonical_quote(self) -> None:
        selected = ("import-a",)
        value = snapshot(list(selected), [projected_observation("import-a")])
        repository = candidate_repository(value, [original_source_message("import-a")])
        value["observations"][0]["evidence"][0]["exact_text"] = "I enjoy evening walks."

        result = answer_selected_imports(
            "What do I enjoy about morning walks?",
            context(selected),
            value,
            repository,
            now=NOW,
        )

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["evidence"][0]["exact_text"], EVIDENCE_TEXT)

    def test_forged_snapshot_claim_does_not_override_canonical_claim(self) -> None:
        selected = ("import-a",)
        value = snapshot(list(selected), [projected_observation("import-a")])
        repository = candidate_repository(value, [original_source_message("import-a")])
        value["observations"][0]["observation"]["claim"] = "Avoids morning walks"

        result = answer_selected_imports(
            "What do I enjoy about morning walks?",
            context(selected),
            value,
            repository,
            now=NOW,
        )

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["answer"], "Enjoys morning walks")

    def test_candidate_or_evidence_absent_from_snapshot_cannot_answer(self) -> None:
        selected = ("import-a",)
        value = snapshot(list(selected), [projected_observation("import-a")])
        repository = candidate_repository(value, [original_source_message("import-a")])
        candidate_absent = snapshot(list(selected), [])
        evidence_absent = snapshot(list(selected), [projected_observation("import-a")])
        evidence_absent["observations"][0]["evidence"] = []

        for current_snapshot in (candidate_absent, evidence_absent):
            result = answer_selected_imports(
                "What do I enjoy about morning walks?",
                context(selected),
                current_snapshot,
                repository,
                now=NOW,
            )
            self.assertEqual(result["status"], "abstained")
            self.assertIsNone(result["answer"])
            self.assertEqual(result["evidence"], [])


if __name__ == "__main__":
    unittest.main()
