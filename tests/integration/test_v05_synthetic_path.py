"""Connected synthetic source-to-evidence path without human-gold claims."""

from __future__ import annotations

import json
from pathlib import Path
import unittest

from eidos.dataset.chunking import chunk_source_record
from eidos.dataset.config import load_dataset_config
from eidos.dataset.pipeline import load_released_source_record
from eidos.dataset.releases import MANIFEST_RELATIVE_PATH
from eidos.dataset.rights import SYNTHETIC_PURPOSE
from eidos.quality.v05_mapping_eval import (
    DatasetSplit,
    assign_group_splits,
    create_mapping_candidate,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class V05SyntheticPathTests(unittest.TestCase):
    def test_release_to_exact_candidate_and_versioned_group_split(self) -> None:
        loaded = load_released_source_record(
            MANIFEST_RELATIVE_PATH,
            REPOSITORY_ROOT,
            requested_purpose=SYNTHETIC_PURPOSE,
        )
        config = load_dataset_config(loaded.release)
        registry = json.loads(loaded.release.registry_path.read_bytes())

        # This deterministic character counter is test-only, not a selected tokenizer.
        chunks = chunk_source_record(
            loaded.source_record,
            lambda text: len(text),
            max_tokens=config.max_chunk_tokens,
        )
        user_chunks = tuple(chunk for chunk in chunks if chunk.primary.evidence.locator.role == "user")
        self.assertEqual(len(user_chunks), 1)
        candidate = create_mapping_candidate(
            example_id="v05-example-walk-001",
            source_record=loaded.source_record,
            source_chunk=user_chunks[0],
            registry=registry,
            mapper_version=config.mapper_version,
        )
        message = loaded.source_record.messages[0]
        self.assertEqual(
            candidate.source_evidence.evidence.validate_against(message.text),
            message.text,
        )
        self.assertEqual(candidate.source_evidence.evidence.locator.message_id, message.message_id)
        self.assertEqual(candidate.registry_version, "ulm-synthetic-v1")
        self.assertEqual(candidate.mapper_version, "synthetic-registry-mapper-v2")
        self.assertEqual(candidate.source_locator.role, message.role)
        self.assertEqual(candidate.source_locator.source_time, message.source_time)
        self.assertTrue(candidate.display_abstained)
        self.assertEqual(candidate.lexical_overlap_score, 0.0)
        self.assertEqual(candidate.rationale, "no_supported_match")
        self.assertEqual(candidate.coverage_gap_reason, "no_lexical_support")
        self.assertIn(candidate.concept_id, {item["concept_id"] for item in registry["concepts"]})

        split = assign_group_splits(
            (loaded.source_record.conversation_group_id,),
            seed=config.split_seed,
            held_out_fraction=config.held_out_fraction,
        )
        self.assertEqual(split.split_version, config.split_version)
        self.assertEqual(len(split.assignments), 1)
        self.assertIn(split.assignments[0].split, {DatasetSplit.TRAIN, DatasetSplit.HELD_OUT})
        # The fixture contains no independent human reviews or adjudication; no
        # precision/Wilson metric can be derived from this path.


if __name__ == "__main__":
    unittest.main()
