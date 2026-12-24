from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

import pytest

from eidos.evaluation.rights import DescriptorBinding, authorize_current, withdraw
from eidos.evaluation.transform import (
    CandidateSpan,
    SourceNotAuthorized,
    transform_synthetic_source,
)

RIGHTS = (Path(__file__).parent / "fixtures" / "synthetic_release.rights.json").read_bytes()
RIGHTS_SHA = "7b9e17c62b42a52fa5931c6fdda7a4ef29016f5a94d9beee12f0d3871736e989"
DESCRIPTOR = DescriptorBinding(
    "v1", "c7aa26faa9e830505f1eaaa33e2cc484ce9790fe5f1af35eeb56be895edc35e9",
    "synthetic:eval-catalog-row-001", "r1",
)
NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)
SOURCE = "별빛 여우가 빛난다.\nCafe\u0301 and moon."


class CountingSource:
    def __init__(self, path: Path):
        self.path = path
        self.reads = 0

    def read_bytes(self) -> bytes:
        self.reads += 1
        return self.path.read_bytes()


def candidate(candidate_id: str, text: str, group: str, split: str,
              *, start: int | None = None) -> CandidateSpan:
    start = SOURCE.index(text) if start is None else start
    return CandidateSpan(
        candidate_id, group, split, "ko" if group.endswith("A") else "en",
        start, start + len(text), sha256(text.encode()).hexdigest(),
        f"{DESCRIPTOR.source_id}@{DESCRIPTOR.source_revision}#chars={start}:{start + len(text)}",
    )


@pytest.fixture
def context(tmp_path):
    registry = tmp_path / "withdrawals"
    registry.mkdir()
    source = tmp_path / "synthetic-source.txt"
    source.write_bytes(SOURCE.encode("utf-8"))
    return CountingSource(source), registry


def transform(source, registry, *, rights=RIGHTS, rights_sha=RIGHTS_SHA,
              when=NOW, digest=None, candidates=None):
    return transform_synthetic_source(
        source, rights_manifest_bytes=rights, rights_manifest_sha256=rights_sha,
        withdrawal_registry=registry, descriptor=DESCRIPTOR,
        expected_source_sha256=digest or sha256(SOURCE.encode()).hexdigest(),
        evaluated_at=when,
        candidates=candidates if candidates is not None else (
            candidate("candidate-fox", "여우", "synthetic-conversation-A", "train"),
            candidate("candidate-cafe", "Cafe\u0301", "synthetic-conversation-B", "validation"),
        ),
    )


def test_authorized_transform_preserves_unicode_offsets_hashes_and_lineage(context):
    source, registry = context
    first = transform(source, registry)
    second = transform(source, registry)
    assert source.reads == 2 and first == second
    assert first.source_sha256 == sha256(SOURCE.encode()).hexdigest()
    assert first.rights_manifest_sha256 == RIGHTS_SHA
    assert first.m3_descriptor_sha256 == DESCRIPTOR.sha256
    assert first.transform_version == "v0.5-m4-unicode-evidence-v1"
    assert first.normalization_version == "NFC-Unicode-16.0.0"
    assert first.split_version == "v0.5-m3-group-split-v1"
    assert [outcome.decision for outcome in first.outcomes] == ["candidate", "candidate"]
    assert first.outcomes[0].start == SOURCE.index("여우")  # code-point, not UTF-8 byte offset
    assert first.outcomes[1].exact_text_sha256 != first.outcomes[1].normalized_text_sha256
    assert first.source_sha256 == "5bd82c122b817d490dc0907dae74e660ef81aab1f517f496c289a1e247e6a2bc"
    assert first.output_sha256 == "05f66b862a0e8ea28568055458022eec1711f6083911d5c0b961e385b161f409"
    assert first.output_sha256 == second.output_sha256


@pytest.mark.parametrize("reason,rights,rights_sha,when,withdrawn", [
    ("withdrawal_state_unavailable", RIGHTS, RIGHTS_SHA, NOW, False),
    ("unapproved_release_binding", RIGHTS, "0" * 64, NOW, False),
    ("expired", RIGHTS, RIGHTS_SHA, datetime(2027, 12, 31, tzinfo=timezone.utc), False),
    ("withdrawn_or_unknown_state", RIGHTS, RIGHTS_SHA, NOW, True),
])
def test_denial_happens_before_source_open(context, reason, rights, rights_sha, when, withdrawn):
    source, registry = context
    if reason == "withdrawal_state_unavailable":
        registry.rmdir()
    if withdrawn:
        withdraw(registry, RIGHTS_SHA)
    with pytest.raises(SourceNotAuthorized, match=reason):
        transform(source, registry, rights=rights, rights_sha=rights_sha, when=when)
    assert source.reads == 0


def test_exact_source_bytes_must_match_before_transform(context):
    source, registry = context
    source.path.write_bytes((SOURCE + " changed").encode())
    with pytest.raises(SourceNotAuthorized, match="source_digest_mismatch"):
        transform(source, registry)
    assert source.reads == 1


def test_modified_terms_or_alternate_descriptor_cannot_be_promoted_by_caller(context):
    source, registry = context
    altered = RIGHTS.replace(b'"v1-local-only"', b'"v2-local-only"')
    with pytest.raises(SourceNotAuthorized, match="manifest_mismatch"):
        transform(source, registry, rights=altered)
    with pytest.raises(SourceNotAuthorized, match="unapproved_release_binding"):
        transform_synthetic_source(
            source, rights_manifest_bytes=RIGHTS, rights_manifest_sha256=RIGHTS_SHA,
            withdrawal_registry=registry,
            descriptor=DescriptorBinding("v2", DESCRIPTOR.sha256,
                                         DESCRIPTOR.source_id, DESCRIPTOR.source_revision),
            expected_source_sha256=sha256(SOURCE.encode()).hexdigest(),
            evaluated_at=NOW, candidates=(),
        )
    assert source.reads == 0


def test_offset_split_and_tie_abstain_without_approving_hlm(context):
    source, registry = context
    valid = candidate("valid", "여우", "synthetic-conversation-A", "train")
    wrong_offset = candidate("offset", "여우", "synthetic-conversation-A", "train", start=0)
    wrong_split = candidate("split", "moon", "synthetic-conversation-B", "train")
    tied = candidate("tie", "moon", "synthetic-conversation-B", "validation")
    result = transform(source, registry, candidates=(valid, wrong_offset, wrong_split, tied, tied))
    assert [o.reason for o in result.outcomes] == [
        None, "source_digest_mismatch", "split_mismatch",
        "ambiguous_candidate_tie", "ambiguous_candidate_tie",
    ]
    assert result.outcomes[0].decision == "candidate"
    assert all(outcome.decision == "abstained" for outcome in result.outcomes[1:])
    assert all(outcome.source_locator is None for outcome in result.outcomes[1:])


def test_claimed_locator_must_match_verified_source_and_offset(context):
    source, registry = context
    good = candidate("fox", "여우", "synthetic-conversation-A", "train")
    bad = CandidateSpan(**{**good.__dict__, "source_locator": "invented:some-other-source#chars=0:2"})
    result = transform(source, registry, candidates=(bad,))
    assert result.outcomes[0].decision == "abstained"
    assert result.outcomes[0].reason == "locator_mismatch"


def test_claimed_language_must_match_synthetic_source_group(context):
    source, registry = context
    good = candidate("fox", "여우", "synthetic-conversation-A", "train")
    bad = CandidateSpan(**{**good.__dict__, "language": "en"})
    result = transform(source, registry, candidates=(bad,))
    assert result.outcomes[0].reason == "language_mismatch"


def test_withdrawal_blocks_replay_review_and_publication_without_reopening_source(context):
    source, registry = context
    prior = transform(source, registry)
    assert prior.output_sha256
    withdraw(registry, RIGHTS_SHA)
    with pytest.raises(SourceNotAuthorized, match="withdrawn_or_unknown_state"):
        transform(source, registry)
    assert source.reads == 1
    for operation in ("review", "regenerate", "publish"):
        assert not authorize_current(
            RIGHTS, registry=registry, expected_manifest_sha256=RIGHTS_SHA,
            expected_descriptor=DESCRIPTOR, operation=operation,
            evaluated_at=NOW,
        ).allowed
