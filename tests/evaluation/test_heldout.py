"""E75 evaluates frozen synthetic cases only after the current rights gate."""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from eidos.evaluation.heldout import (
    BASELINE_VERSION, MUSIC_CONCEPT_ID, HeldoutNotAuthorized,
    evaluate_heldout, fixture_hlm_baseline,
)


FIXTURES = Path(__file__).parent / "fixtures"


class CountingSource:
    def __init__(self):
        self.reads = 0

    def read_bytes(self):
        self.reads += 1
        raise AssertionError("source must not be read without current authorization")


def test_baseline_frozen_on_separate_invented_development_examples():
    assert BASELINE_VERSION == "v0.5-m6-fixture-id-hlm-v1"
    for language, text in (("ko", "저는 음악을 좋아해요."), ("en", "I enjoy music.")):
        result = fixture_hlm_baseline(text, role="user", language=language)
        assert (result.decision, result.concept_id) == ("mapped", MUSIC_CONCEPT_ID)
    for language, text in (
        ("ko", "저는 음악을 좋아하지 않아요."),
        ("ko", "만약 저는 음악을 좋아한다면"),
        ("en", "I do not enjoy music."),
        ("en", "If I enjoy music, perhaps"),
        ("en", 'She wrote "I enjoy music."'),
    ):
        result = fixture_hlm_baseline(text, role="user", language=language)
        assert (result.decision, result.concept_id) == ("abstain", None)
    assert fixture_hlm_baseline("I enjoy music.", role="assistant", language="en").decision == "abstain"


def test_missing_withdrawal_state_denies_before_heldout_source_read(tmp_path):
    source = CountingSource()
    with pytest.raises(HeldoutNotAuthorized, match="withdrawal_state_unavailable"):
        evaluate_heldout(
            source,
            fixture_dir=FIXTURES,
            withdrawal_registry=tmp_path / "missing",
            evaluated_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
        )
    assert source.reads == 0
