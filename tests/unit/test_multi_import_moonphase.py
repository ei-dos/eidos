from __future__ import annotations

import unittest

from eidos.memory.multi_import import project_multi_import_moonphase


SNAPSHOT_AT = "2026-11-26T12:00:00Z"


def bundle(
    import_id: str,
    claim: str,
    *,
    message_id: str | None = None,
    status: str = "completed",
    consent_status: str = "verified",
    retention_due_at: str = "2027-01-01T00:00:00Z",
    source_time: object = None,
    text: str = "I enjoy morning walks.",
) -> dict:
    message_id = message_id or f"message-{import_id}"
    candidate_id = f"candidate-{import_id}"
    span_id = f"evidence-{import_id}"
    end = len(text)
    return {
        "source_import": {
            "source_import_id": import_id,
            "user_id": "synthetic-user",
            "status": status,
            "consent_status": consent_status,
            "retention_due_at": retention_due_at,
        },
        "records": [{
            "candidate": {
                "observation_candidate_id": candidate_id,
                "user_id": "synthetic-user",
                "source_import_id": import_id,
                "dimension_id": "preferences",
                "claim": claim,
                "epistemic_type": "observation",
                "confidence": None,
                "candidate_status": "evidence_validated",
            },
            "ulm_mapping": {
                "observation_id": candidate_id,
                "status": "mapped",
                "concept_id": "synthetic:morning-walk",
                "mapping_confidence": 1.0,
                "registry_version": "ulm-synthetic-v1",
            },
            "source_message": {
                "message_id": message_id,
                "source_message_id": f"source-{message_id}",
                "user_id": "synthetic-user",
                "source_import_id": import_id,
                "role": "user",
                "source_message_time": source_time,
                "content_parts": [{
                    "content_part_id": f"part-{import_id}",
                    "type": "text",
                    "text": text,
                }],
            },
            "evidence_spans": [{
                "evidence_span_id": span_id,
                "observation_candidate_id": candidate_id,
                "source_import_id": import_id,
                "message_id": message_id,
                "content_part_id": f"part-{import_id}",
                "start_offset": 0,
                "end_offset": end,
                "offset_unit": "unicode_code_point",
                "validation_status": "valid",
                "attribution_status": "direct_evidence",
                "attribution_reason": "USER_AUTHORED_SPAN",
                "label_verification": "verified",
            }],
        }],
    }


class MultiImportMoonphaseTests(unittest.TestCase):
    def test_aggregates_only_selected_committed_exact_evidence_with_lineage(self) -> None:
        newer = bundle("import-b", "Enjoys morning walks", source_time="2026-05-01T09:00:00Z")
        older = bundle("import-a", "Enjoys morning walks", source_time="2026-01-01T09:00:00Z")
        unselected = bundle("import-outside", "Enjoys cycling")

        result = project_multi_import_moonphase(
            [older, newer, unselected], ["import-b", "import-a"], snapshot_at=SNAPSHOT_AT
        )

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["lineage"]["selected_source_import_ids"], ["import-b", "import-a"])
        self.assertEqual(result["lineage"]["included_source_import_ids"], ["import-b", "import-a"])
        self.assertEqual([item["source_import_id"] for item in result["observations"]], ["import-a", "import-b"])
        first = result["observations"][0]
        self.assertEqual(first["source_message"]["message_id"], "message-import-a")
        self.assertEqual(first["evidence"][0]["evidence_span_id"], "evidence-import-a")
        self.assertEqual(first["evidence"][0]["exact_text"], "I enjoy morning walks.")
        self.assertEqual(first["mapping"]["mapping_confidence"], 1.0)
        self.assertNotIn("score", first["observation"])
        self.assertEqual(result["conflicts"], [])

    def test_excludes_deleted_expired_uncommitted_and_unverified_imports(self) -> None:
        imports = [
            bundle("deleted", "X", status="deleted"),
            bundle("expired", "X", retention_due_at="2026-11-26T12:00:00Z"),
            bundle("processing", "X", status="processing"),
            bundle("unconsented", "X", consent_status="pending"),
        ]
        result = project_multi_import_moonphase(
            imports, ["deleted", "expired", "processing", "unconsented"], snapshot_at=SNAPSHOT_AT
        )

        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["observations"], [])
        self.assertEqual(
            [item["reason"] for item in result["lineage"]["excluded_source_imports"]],
            ["deleted_or_pending_deletion", "retention_expired", "import_not_committed", "consent_not_verified"],
        )

    def test_unknown_source_message_time_is_preserved_as_unknown(self) -> None:
        result = project_multi_import_moonphase(
            [bundle("import-a", "Enjoys a walk")], ["import-a"], snapshot_at=SNAPSHOT_AT
        )
        self.assertEqual(result["observations"][0]["source_message"]["time"], {"kind": "unknown", "value": None})

    def test_conflicts_are_reported_without_selecting_a_winner(self) -> None:
        result = project_multi_import_moonphase(
            [bundle("import-a", "Enjoys morning walks"), bundle("import-b", "Avoids morning walks")],
            ["import-a", "import-b"],
            snapshot_at=SNAPSHOT_AT,
        )
        self.assertEqual(len(result["conflicts"]), 1)
        self.assertEqual(result["conflicts"][0]["dimension_id"], "preferences")
        self.assertEqual(len(result["conflicts"][0]["claims"]), 2)
        self.assertEqual({item["claim"] for item in result["conflicts"][0]["claims"]}, {
            "Enjoys morning walks", "Avoids morning walks",
        })

    def test_invalid_exact_span_is_not_projected(self) -> None:
        item = bundle("import-a", "Enjoys morning walks")
        item["records"][0]["evidence_spans"][0]["end_offset"] += 1
        result = project_multi_import_moonphase([item], ["import-a"], snapshot_at=SNAPSHOT_AT)
        self.assertEqual(result["status"], "empty")

    def test_empty_selection_has_versioned_empty_snapshot(self) -> None:
        result = project_multi_import_moonphase([], [], snapshot_at=SNAPSHOT_AT)
        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["lineage"]["selection_version"], 0)
        self.assertEqual(result["lineage"]["snapshot_version"], 0)
        self.assertEqual(result["lineage"]["selection_schema_version"], "moonphase-import-selection-v1")
        self.assertEqual(result["lineage"]["snapshot_schema_version"], "moonphase-cumulative-snapshot-v1")
        self.assertEqual(result["lineage"]["selected_source_import_ids"], [])

    def test_cross_owner_selection_is_rejected(self) -> None:
        other_owner = bundle("other", "Enjoys cycling")
        other_owner["source_import"]["user_id"] = "another-synthetic-user"
        other_owner["records"][0]["candidate"]["user_id"] = "another-synthetic-user"
        other_owner["records"][0]["source_message"]["user_id"] = "another-synthetic-user"
        with self.assertRaisesRegex(ValueError, "CROSS_OWNER_IMPORT_SELECTION"):
            project_multi_import_moonphase(
                [bundle("import-a", "Enjoys morning walks"), other_owner],
                ["import-a", "other"],
                snapshot_at=SNAPSHOT_AT,
            )


if __name__ == "__main__":
    unittest.main()
