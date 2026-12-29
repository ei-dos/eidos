from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import pytest


_TENANT_A = "synthetic-issued-owner-tenant-a"
_TENANT_B = "synthetic-issued-owner-tenant-b"
_REQUEST = "eidos-v08-admin-0123456789abcdef0123456789abcdef-item-0000"
_NAMESPACE = "eidos-v08-admin-0123456789abcdef0123456789abcdef"
_SOURCE_A = (f"chatgpt-native:{_NAMESPACE}:conversation-a", "a" * 64)
_SOURCE_B = (f"chatgpt-native:{_NAMESPACE}:conversation-b", "b" * 64)


def _manifest(*, status: str = "active", source_sha256: str | None = None) -> bytes:
    return json.dumps({
        "grant_version": "eidos-owner-local-rights-v1",
        "grant_id": "synthetic-owner-grant-a",
        "status": status,
        "purpose": "owner_local_pilot",
        "scope": "local_only",
        "operations": ["project", "index", "read"],
        "request_namespace": _NAMESPACE,
        "sources": [
            {"source_sha256": source_sha256 or _SOURCE_A[1], "file_locator": "owner-a.json"},
            {"source_sha256": _SOURCE_B[1], "file_locator": "owner-b.json"},
        ],
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")


def test_owner_local_grant_is_bound_to_issued_tenant_exact_sources_and_current_digest() -> None:
    from eidos.application.owner_local_rights import (
        load_owner_local_grant,
        owner_local_operation_allowed,
    )

    raw = _manifest()
    expected_sha256 = hashlib.sha256(raw).hexdigest()
    grant = load_owner_local_grant(raw, expected_sha256=expected_sha256,
                                   issued_owner_tenant_id=_TENANT_A)
    assert grant.tenant_id == _TENANT_A

    assert owner_local_operation_allowed(
        grant, tenant_id=_TENANT_A, source_id=_SOURCE_A[0], source_sha256=_SOURCE_A[1],
        operation="project", request_id=_REQUEST, source_locator="owner-a.json#/0",
        current_grant_sha256=expected_sha256,
    )
    assert owner_local_operation_allowed(
        grant, tenant_id=_TENANT_A, source_id=_SOURCE_B[0], source_sha256=_SOURCE_B[1],
        operation="index", request_id=_REQUEST, source_locator="owner-b.json#/1",
        current_grant_sha256=expected_sha256,
    )
    assert not owner_local_operation_allowed(
        grant, tenant_id=_TENANT_A,
        source_id=f"chatgpt-native:{_REQUEST}:conversation-a", source_sha256=_SOURCE_A[1],
        operation="read", request_id=_REQUEST, source_locator="owner-a.json#/0",
        current_grant_sha256=expected_sha256,
    )
    assert not owner_local_operation_allowed(
        grant, tenant_id=_TENANT_A, source_id=_SOURCE_A[0], source_sha256=_SOURCE_A[1],
        operation="read", request_id="eidos-v08-admin-ffffffffffffffffffffffffffffffff-item-0000",
        source_locator="owner-a.json#/0", current_grant_sha256=expected_sha256,
    )
    assert not owner_local_operation_allowed(
        grant, tenant_id=_TENANT_A, source_id=_SOURCE_A[0], source_sha256=_SOURCE_A[1],
        operation="read", request_id=_REQUEST, source_locator="owner-b.json#/0",
        current_grant_sha256=expected_sha256,
    )
    assert not owner_local_operation_allowed(
        grant, tenant_id=_TENANT_A, source_id=_SOURCE_A[0], source_sha256=_SOURCE_A[1],
        operation="read", request_id=_REQUEST, source_locator="owner-a.json#/-1",
        current_grant_sha256=expected_sha256,
    )
    assert not owner_local_operation_allowed(
        grant, tenant_id=_TENANT_B, source_id=_SOURCE_A[0], source_sha256=_SOURCE_A[1],
        operation="read", request_id=_REQUEST, source_locator="owner-a.json#/0",
        current_grant_sha256=expected_sha256,
    )
    assert not owner_local_operation_allowed(
        grant, tenant_id=_TENANT_A, source_id=_SOURCE_A[0], source_sha256="c" * 64,
        operation="read", request_id=_REQUEST, source_locator="owner-a.json#/0",
        current_grant_sha256=expected_sha256,
    )
    assert not owner_local_operation_allowed(
        grant, tenant_id=_TENANT_A, source_id=_SOURCE_A[0], source_sha256=_SOURCE_A[1],
        operation="read", request_id=_REQUEST, source_locator="owner-a.json#/0",
        current_grant_sha256="d" * 64,
    )

    revoked = _manifest(status="revoked")
    with pytest.raises(LookupError):
        load_owner_local_grant(
            revoked, expected_sha256=hashlib.sha256(revoked).hexdigest(),
            issued_owner_tenant_id=_TENANT_A,
        )

    changed = _manifest(source_sha256="e" * 64)
    with pytest.raises(LookupError):
        load_owner_local_grant(changed, expected_sha256=expected_sha256,
                               issued_owner_tenant_id=_TENANT_A)


@pytest.mark.parametrize(("tenant_id", "source_id", "source_sha256"), [
    (_TENANT_B, _SOURCE_A[0], _SOURCE_A[1]),
    (_TENANT_A, "chatgpt-native:synthetic-ungranted-source", "c" * 64),
])
def test_projection_denies_cross_tenant_or_ungranted_source_before_loading_payload(
    tenant_id, source_id, source_sha256,
) -> None:
    from types import SimpleNamespace

    from eidos.application.owner_local_rights import load_owner_local_grant
    from eidos.application.projection import project_selected_native

    raw = _manifest()
    digest = hashlib.sha256(raw).hexdigest()
    grant = load_owner_local_grant(
        raw, expected_sha256=digest, issued_owner_tenant_id=_TENANT_A,
    )

    class MetadataOnlyRepository:
        payload_reads = 0

        def get_active_import_selection(self, _tenant):
            return SimpleNamespace(generation=7, aliases=((_REQUEST, 0, "import-a"),))

        def get_request(self, _tenant, _request):
            return {
                "request": {"status": "completed"},
                "items": [{
                    "item_order": 0, "import_id": "import-a",
                    "source_id": source_id, "source_revision": "synthetic-rev-1",
                    "source_sha256": source_sha256, "source_locator": "owner-a.json#/0",
                }],
            }

        def get_request_import(self, *_args):
            self.payload_reads += 1
            raise AssertionError("payload access must follow a passing current grant")

    repository = MetadataOnlyRepository()
    with pytest.raises(LookupError):
        project_selected_native(
            repository, tenant_id=tenant_id, conversation_choice=1,
            selection_generation=7,
            start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
            end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
            timezone_name="UTC", embedding=object(), meaning_vector_engine=object(),
            rights_manifest_bytes=None, owner_local_rights_provider=lambda: grant,
        )
    assert repository.payload_reads == 0


def test_projection_allows_exact_issued_grant_to_reach_existing_projection_boundary(monkeypatch) -> None:
    from types import SimpleNamespace

    from eidos.application.owner_local_rights import load_owner_local_grant
    import eidos.application.projection as projection
    from eidos.storage.evidence import StoredProjectionUnavailable

    raw = _manifest()
    grant = load_owner_local_grant(
        raw, expected_sha256=hashlib.sha256(raw).hexdigest(),
        issued_owner_tenant_id=_TENANT_A,
    )

    class MetadataOnlyRepository:
        payload_reads = 0

        def get_active_import_selection(self, _tenant):
            return SimpleNamespace(generation=7, aliases=((_REQUEST, 0, "import-a"),))

        def get_request(self, _tenant, _request):
            return {
                "request": {"status": "completed"},
                "items": [{
                    "item_order": 0, "import_id": "import-a",
                    "source_id": _SOURCE_A[0], "source_revision": "synthetic-rev-1",
                    "source_sha256": _SOURCE_A[1], "source_locator": "owner-a.json#/0",
                }],
            }

        def get_request_import(self, *_args):
            self.payload_reads += 1
            return {"request_provenance": {"source_sha256": _SOURCE_A[1]}}

    def fail_at_existing_selection_validation(*_args, **_kwargs):
        raise StoredProjectionUnavailable("synthetic structural stop")

    monkeypatch.setattr(projection, "_validate_native_selection", fail_at_existing_selection_validation)
    repository = MetadataOnlyRepository()
    with pytest.raises(LookupError):
        projection.project_selected_native(
            repository, tenant_id=_TENANT_A, conversation_choice=1,
            selection_generation=7,
            start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
            end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
            timezone_name="UTC", embedding=object(), meaning_vector_engine=object(),
            rights_manifest_bytes=None, owner_local_rights_provider=lambda: grant,
        )
    assert repository.payload_reads == 1


def test_projection_rechecks_owner_grant_before_payload_read() -> None:
    from types import SimpleNamespace

    from eidos.application.owner_local_rights import load_owner_local_grant
    from eidos.application.projection import project_selected_native

    raw = _manifest()
    grant = load_owner_local_grant(
        raw, expected_sha256=hashlib.sha256(raw).hexdigest(),
        issued_owner_tenant_id=_TENANT_A,
    )

    class MetadataOnlyRepository:
        payload_reads = 0

        def get_active_import_selection(self, _tenant):
            return SimpleNamespace(generation=7, aliases=((_REQUEST, 0, "import-a"),))

        def get_request(self, _tenant, _request):
            return {
                "request": {"status": "completed"},
                "items": [{
                    "item_order": 0, "import_id": "import-a",
                    "source_id": _SOURCE_A[0], "source_revision": "synthetic-rev-1",
                    "source_sha256": _SOURCE_A[1], "source_locator": "owner-a.json#/0",
                }],
            }

        def get_request_import(self, *_args):
            self.payload_reads += 1
            raise AssertionError("revoked grant must stop before payload access")

    calls = 0

    def revoke_after_initial_check():
        nonlocal calls
        calls += 1
        return grant if calls == 1 else None

    repository = MetadataOnlyRepository()
    with pytest.raises(LookupError):
        project_selected_native(
            repository, tenant_id=_TENANT_A, conversation_choice=1,
            selection_generation=7,
            start_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
            end_utc=datetime(2026, 1, 2, tzinfo=timezone.utc),
            timezone_name="UTC", embedding=object(), meaning_vector_engine=object(),
            rights_manifest_bytes=None, owner_local_rights_provider=revoke_after_initial_check,
        )
    assert calls == 2
    assert repository.payload_reads == 0
