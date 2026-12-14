from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json

import pytest

from eidos.analytics.rights import (
    RIGHTS_MANIFEST_VERSION,
    SELF_AUTHORED_TERMS_ID,
    SELF_AUTHORED_TERMS_VERSION,
    SourceIdentity,
    evaluate_rights,
)


EVALUATED_AT = datetime(2026, 12, 14, tzinfo=timezone.utc)
SOURCE = SourceIdentity(
    source_id="invented:analytics-rights-fixture",
    revision="synthetic-revision-1",
    sha256="a" * 64,
)


def _manifest(**changes: object) -> bytes:
    metadata: dict[str, object] = {
        "manifest_version": RIGHTS_MANIFEST_VERSION,
        "source_id": SOURCE.source_id,
        "source_revision": SOURCE.revision,
        "source_sha256": SOURCE.sha256,
        "terms_id": SELF_AUTHORED_TERMS_ID,
        "terms_version": SELF_AUTHORED_TERMS_VERSION,
        "provenance": "self_authored_synthetic",
        "license": "self_authored_local_synthetic_aggregation",
        "attribution": "EIDOS self-authored invented-ID synthetic metadata",
        "purpose": "local_synthetic_aggregation",
        "read_transform_allowed": True,
        "derivative_rights": "allow",
        "local_publication_allowed": True,
        "redistribution_rights": "deny",
        "rights_expires_at": "2027-12-14T00:00:00Z",
        "retention_until": "2027-06-14T00:00:00Z",
    }
    metadata.update(changes)
    return (json.dumps(metadata, sort_keys=True, separators=(",", ":")) + "\n").encode()


def test_approved_synthetic_metadata_allows_separate_operations_and_binds_exact_manifest() -> None:
    manifest = _manifest()
    result = evaluate_rights(
        manifest,
        expected_source=SOURCE,
        evaluated_at=EVALUATED_AT,
    )

    expected_digest = sha256(manifest).hexdigest()
    for decision in (result.read_transform, result.local_publication):
        assert decision.allowed is True
        assert decision.reason_codes == ()
        assert decision.manifest_version == RIGHTS_MANIFEST_VERSION
        assert decision.manifest_sha256 == expected_digest
        assert decision.source == SOURCE


def test_local_publication_can_be_denied_while_read_transform_remains_allowed() -> None:
    result = evaluate_rights(
        _manifest(local_publication_allowed=False),
        expected_source=SOURCE,
        evaluated_at=EVALUATED_AT,
    )

    assert result.read_transform.allowed is True
    assert result.local_publication.allowed is False
    assert result.local_publication.reason_codes == ("local_publication_not_granted",)


def test_matching_unapproved_source_id_cannot_claim_self_authored_terms() -> None:
    unapproved_source = SourceIdentity(
        source_id="publisher:external-catalog",
        revision=SOURCE.revision,
        sha256=SOURCE.sha256,
    )
    result = evaluate_rights(
        _manifest(source_id=unapproved_source.source_id),
        expected_source=unapproved_source,
        evaluated_at=EVALUATED_AT,
    )

    assert result.read_transform.allowed is False
    assert result.local_publication.allowed is False
    assert "source_identity_not_approved" in result.read_transform.reason_codes
    assert "source_identity_not_approved" in result.local_publication.reason_codes


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"terms_version": "unknown-v9"}, "unknown_terms"),
        ({"rights_expires_at": "2026-12-13T23:59:59Z"}, "rights_expired"),
        ({"retention_until": "2026-12-13T23:59:59Z"}, "retention_expired"),
        ({"redistribution_rights": "allow"}, "rights_conflict"),
        ({"derivative_rights": "conditional"}, "unknown_rights"),
        ({"derivative_rights": []}, "unknown_rights"),
        ({"terms_version": ["unknown-v9"]}, "unknown_terms"),
        ({"purpose": "external_release"}, "purpose_not_authorized"),
        ({"license": "unknown-license"}, "rights_conflict"),
        ({"source_id": "invented:other-source"}, "source_identity_mismatch"),
        ({"source_revision": "synthetic-revision-2"}, "source_identity_mismatch"),
        ({"source_sha256": "b" * 64}, "source_identity_mismatch"),
        ({"manifest_version": "unknown-v2"}, "unknown_manifest_version"),
    ],
)
def test_unknown_expired_conflicting_or_mismatched_rights_are_denied(
    changes: dict[str, object], reason: str,
) -> None:
    result = evaluate_rights(
        _manifest(**changes), expected_source=SOURCE, evaluated_at=EVALUATED_AT,
    )

    assert result.read_transform.allowed is False
    assert result.local_publication.allowed is False
    assert reason in result.read_transform.reason_codes
    assert reason in result.local_publication.reason_codes


def test_missing_manifest_fields_fail_closed() -> None:
    metadata = json.loads(_manifest())
    del metadata["attribution"]
    result = evaluate_rights(
        json.dumps(metadata).encode(), expected_source=SOURCE, evaluated_at=EVALUATED_AT,
    )

    assert result.read_transform.allowed is False
    assert result.local_publication.allowed is False
    assert "manifest_fields_invalid" in result.read_transform.reason_codes


def test_changed_manifest_bytes_fail_against_pinned_checksum() -> None:
    original = _manifest()
    original_result = evaluate_rights(
        original, expected_source=SOURCE, evaluated_at=EVALUATED_AT,
    )
    changed = _manifest(attribution="Changed attribution for same invented source")
    result = evaluate_rights(
        changed,
        expected_source=SOURCE,
        evaluated_at=EVALUATED_AT,
        expected_manifest_sha256=original_result.read_transform.manifest_sha256,
    )

    assert result.read_transform.allowed is False
    assert result.local_publication.allowed is False
    assert "manifest_checksum_mismatch" in result.read_transform.reason_codes
    assert result.read_transform.manifest_sha256 != original_result.read_transform.manifest_sha256


@pytest.mark.parametrize("manifest", [b"not-json", b"[]", b"\xff"])
def test_malformed_metadata_manifest_is_denied(manifest: bytes) -> None:
    result = evaluate_rights(
        manifest, expected_source=SOURCE, evaluated_at=EVALUATED_AT,
    )

    assert result.read_transform.allowed is False
    assert result.local_publication.allowed is False
    assert "manifest_invalid" in result.read_transform.reason_codes


def test_duplicate_manifest_fields_are_denied() -> None:
    duplicate = b'{"manifest_version":"eidos-analytics-rights-v1","manifest_version":"unknown"}'
    result = evaluate_rights(
        duplicate, expected_source=SOURCE, evaluated_at=EVALUATED_AT,
    )

    assert result.read_transform.allowed is False
    assert "manifest_invalid" in result.read_transform.reason_codes


def test_timezone_is_required_for_evaluation_time() -> None:
    result = evaluate_rights(
        _manifest(),
        expected_source=SOURCE,
        evaluated_at=datetime(2026, 12, 14),
    )

    assert result.read_transform.allowed is False
    assert "invalid_evaluation_time" in result.read_transform.reason_codes
