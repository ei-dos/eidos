from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

import pytest

from eidos.evaluation.rights import (
    OPERATIONS,
    DescriptorBinding,
    authorize,
    authorize_current,
    withdraw,
)

FIXTURE = Path(__file__).parent / "fixtures" / "synthetic_release.rights.json"
BYTES = FIXTURE.read_bytes()
SHA = sha256(BYTES).hexdigest()
DESCRIPTOR = DescriptorBinding(
    "v1", "c7aa26faa9e830505f1eaaa33e2cc484ce9790fe5f1af35eeb56be895edc35e9",
    "synthetic:eval-catalog-row-001", "r1",
)
NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


def check(data: bytes = BYTES, *, operation="read", expected_sha=SHA,
          descriptor=DESCRIPTOR, when=NOW, withdrawn=frozenset()):
    return authorize(data, expected_manifest_sha256=expected_sha,
                     expected_descriptor=descriptor, operation=operation,
                     evaluated_at=when, withdrawn_manifest_sha256s=withdrawn)


def changed(**fields) -> bytes:
    manifest = json.loads(BYTES)
    manifest.update(fields)
    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()


def test_frozen_manifest_allows_each_explicit_local_synthetic_operation():
    for operation in OPERATIONS:
        decision = check(operation=operation)
        assert decision.allowed and decision.manifest_sha256 == SHA


@pytest.mark.parametrize("data,reason", [
    (b"{}", "manifest_mismatch"),
    (BYTES.replace(b'"verified_by":"CTO02"', b'"verified_by":""'), "manifest_mismatch"),
])
def test_modified_frozen_bytes_fail_before_authorization(data, reason):
    assert check(data).reason == reason


@pytest.mark.parametrize("fields,reason", [
    ({"terms_version": "unknown"}, "unknown_terms"),
    ({"purpose": "public_release"}, "unapproved_scope"),
    ({"source_revision": "r2"}, "descriptor_mismatch"),
    ({"permissions": {"read": True}}, "ambiguous_permissions"),
    ({"permissions": {"read": "yes", "transform": True, "review": True, "regenerate": True, "publish": True}}, "ambiguous_permissions"),
    ({"verified_by": ""}, "missing_identity_or_verifier"),
    ({"provenance": "external"}, "unapproved_provenance"),
])
def test_missing_ambiguous_or_mismatched_rights_fail_closed(fields, reason):
    data = changed(**fields)
    assert check(data, expected_sha=sha256(data).hexdigest()).reason == reason


def test_descriptor_binding_mismatch_and_expiry_deny():
    wrong = DescriptorBinding("v1", "0" * 64, DESCRIPTOR.source_id, DESCRIPTOR.source_revision)
    assert check(descriptor=wrong).reason == "descriptor_mismatch"
    assert check(when=datetime(2027, 12, 31, tzinfo=timezone.utc)).reason == "expired"


def test_each_permission_is_separate_and_denial_does_not_block_other_grants():
    for operation in OPERATIONS:
        manifest = json.loads(BYTES)
        manifest["permissions"][operation] = False
        data = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        digest = sha256(data).hexdigest()
        assert check(data, operation=operation, expected_sha=digest).reason == "permission_denied"
        for other in OPERATIONS:
            if other != operation:
                assert check(data, operation=other, expected_sha=digest).allowed


def test_withdrawal_revokes_prior_allow_for_every_operation_and_stale_replay():
    assert check().allowed
    state = frozenset({SHA})
    for operation in OPERATIONS:
        assert check(operation=operation, withdrawn=state).reason == "withdrawn_or_unknown_state"
    assert check(withdrawn=state).allowed is False


def test_unavailable_withdrawal_state_fails_closed():
    assert check(withdrawn=None).reason == "withdrawn_or_unknown_state"


def test_durable_withdrawal_is_rechecked_for_stale_replay(tmp_path):
    registry = tmp_path / "withdrawals"
    assert authorize_current(BYTES, registry=registry, expected_manifest_sha256=SHA,
                             expected_descriptor=DESCRIPTOR, operation="read",
                             evaluated_at=NOW).reason == "withdrawal_state_unavailable"
    registry.mkdir()
    def decision(operation):
        return authorize_current(BYTES, registry=registry, expected_manifest_sha256=SHA,
                                 expected_descriptor=DESCRIPTOR, operation=operation,
                                 evaluated_at=NOW)
    assert decision("read").allowed
    withdraw(registry, SHA)
    withdraw(registry, SHA)
    for operation in OPERATIONS:
        assert decision(operation).reason == "withdrawn_or_unknown_state"


def test_withdrawal_marker_lookup_error_denies_instead_of_allowing(tmp_path, monkeypatch):
    registry = tmp_path / "withdrawals"
    registry.mkdir()
    marker = registry / SHA
    original_stat = os.stat
    original_lstat = Path.lstat
    stat_hits = []

    def inaccessible_stat(path, *args, **kwargs):
        if str(path) == str(marker):
            stat_hits.append(True)
            raise PermissionError("synthetic marker lookup denied")
        return original_stat(path, *args, **kwargs)

    def inaccessible_lstat(path, *args, **kwargs):
        if path == marker:
            raise PermissionError("synthetic marker lookup denied")
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", inaccessible_stat)
    monkeypatch.setattr(Path, "lstat", inaccessible_lstat)
    assert marker.exists() is False  # Python 3.14 hides the injected lookup error.
    assert stat_hits
    decision = authorize_current(
        BYTES, registry=registry, expected_manifest_sha256=SHA,
        expected_descriptor=DESCRIPTOR, operation="read", evaluated_at=NOW,
    )
    assert not decision.allowed
    assert decision.reason == "withdrawal_state_unavailable"


def test_withdrawal_registry_removed_during_marker_lookup_denies(tmp_path, monkeypatch):
    registry = tmp_path / "withdrawals"
    registry.mkdir()
    marker = registry / SHA
    original_lstat = Path.lstat

    def disappearing_lstat(path, *args, **kwargs):
        if path == marker:
            registry.rmdir()
            raise FileNotFoundError("synthetic registry removed")
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", disappearing_lstat)
    decision = authorize_current(
        BYTES, registry=registry, expected_manifest_sha256=SHA,
        expected_descriptor=DESCRIPTOR, operation="read", evaluated_at=NOW,
    )
    assert not decision.allowed
    assert decision.reason == "withdrawal_state_unavailable"


def test_dangling_withdrawal_marker_remains_withdrawn(tmp_path):
    registry = tmp_path / "withdrawals"
    registry.mkdir()
    (registry / SHA).symlink_to(registry / "missing-target")
    decision = authorize_current(
        BYTES, registry=registry, expected_manifest_sha256=SHA,
        expected_descriptor=DESCRIPTOR, operation="read", evaluated_at=NOW,
    )
    assert not decision.allowed
    assert decision.reason == "withdrawn_or_unknown_state"
