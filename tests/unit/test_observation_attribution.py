from __future__ import annotations

import unittest

from eidos.observations.attribution import attribute_evidence_spans


class ObservationAttributionTests(unittest.TestCase):
    def test_user_authorship_and_quote_adoption_are_structured_and_fail_closed(self):
        spans = [
            {"text": "I agree", "role": "user", "kind": "user_authored", "adoption": "explicit", "adoption_scope": "surrounding_user_span"},
            {"text": "quoted words", "role": "user", "kind": "third_party_quote", "adoption": "explicit"},
            {"text": "maybe", "role": "user", "kind": "user_authored", "adoption": "ambiguous"},
            {"text": "unclassified", "role": "user", "kind": "unknown", "adoption": "none"},
        ]

        attributed = attribute_evidence_spans(spans)

        self.assertEqual(
            [item["attribution_status"] for item in attributed],
            ["uncertain", "context_only", "uncertain", "uncertain"],
        )
        self.assertEqual(attributed[1]["attribution_reason"], "THIRD_PARTY_QUOTE")
        self.assertEqual(attributed[2]["attribution_reason"], "AMBIGUOUS_ADOPTION")
        self.assertEqual(attributed[0]["attribution_reason"], "UNVERIFIED_ATTRIBUTION_LABELS")
        self.assertEqual(attributed[0]["text"], spans[0]["text"])


if __name__ == "__main__":
    unittest.main()
