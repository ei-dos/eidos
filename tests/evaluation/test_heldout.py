"""E75 evaluates frozen synthetic cases only after the current rights gate."""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from eidos.evaluation.heldout import (
    BASELINE_VERSION, MUSIC_CONCEPT_ID, HeldoutNotAuthorized,
    evaluate_heldout, fixture_hlm_baseline,
)
from eidos.evaluation.rights import withdraw
from eidos.evaluation.heldout import RIGHTS_SHA256


FIXTURES = Path(__file__).parent / "fixtures"


class CountingSource:
    def __init__(self):
        self.reads = 0

    def read_bytes(self):
        self.reads += 1
        raise AssertionError("source must not be read without current authorization")


def test_baseline_frozen_on_separate_invented_development_examples():
    assert BASELINE_VERSION == "v0.5-m6-frozen-small-development-rule-hlm-v1"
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


def test_frozen_bilingual_release_reports_per_type_without_source_text(tmp_path):
    registry = tmp_path / "withdrawals"
    registry.mkdir()
    report = evaluate_heldout(
        FIXTURES / "heldout_source.json", fixture_dir=FIXTURES,
        withdrawal_registry=registry,
        evaluated_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
    )
    assert report.baseline_version == BASELINE_VERSION
    assert len(report.cases) == 12
    assert {case.language for case in report.cases} == {"ko", "en"}
    assert {case.group_id for case in report.cases} == {
        "synthetic-heldout-ko-001", "synthetic-heldout-en-001",
    }
    assert sum(item.cases for item in report.by_type) == 12
    assert sum(item.positives + item.misses for item in report.by_type) == 2
    assert sum(item.false_positives for item in report.by_type) == 0
    assert all(case.source_locator and case.exact_text_sha256 for case in report.cases)
    assert all("text" not in case.__dict__ for case in report.cases)
    assert "frozen_small_development_rule_baseline" in report.limits
    assert "no_generalized_rule_or_population_quality_claim" in report.limits


def test_withdrawal_denies_stale_heldout_replay_before_source_read(tmp_path):
    registry = tmp_path / "withdrawals"
    registry.mkdir()
    withdraw(registry, RIGHTS_SHA256)
    source = CountingSource()
    with pytest.raises(HeldoutNotAuthorized, match="withdrawn_or_unknown_state"):
        evaluate_heldout(
            source, fixture_dir=FIXTURES, withdrawal_registry=registry,
            evaluated_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
        )
    assert source.reads == 0


def test_withdrawal_during_source_read_denies_result_release(tmp_path):
    registry = tmp_path / "withdrawals"
    registry.mkdir()

    class RevokingSource:
        def read_bytes(self):
            source_bytes = (FIXTURES / "heldout_source.json").read_bytes()
            withdraw(registry, RIGHTS_SHA256)
            return source_bytes

    with pytest.raises(HeldoutNotAuthorized, match="review:withdrawn_or_unknown_state"):
        evaluate_heldout(
            RevokingSource(), fixture_dir=FIXTURES, withdrawal_registry=registry,
            evaluated_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
        )
