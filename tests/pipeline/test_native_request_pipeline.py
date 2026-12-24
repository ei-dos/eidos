from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from eidos.application import delete_import_request_item, import_native_exports
from eidos.application import import_native_exports
from eidos.storage import NativeRequestItem
from eidos.storage.repository import RequestResult

FIXTURES = Path(__file__).parents[1] / "ingestion" / "fixtures" / "native_chatgpt"


class NativeRequestRepository:
    """Small request/job/outbox seam for pipeline contract tests."""

    def __init__(self):
        self.requests = {}
        self.prepared = []
        self.processed = []
        self.direct_imports = []
        self.status_reads = []
        self.outbox_events = []

    def prepare_native_request(self, tenant_id, request_id, items):
        items = tuple(items)
        fingerprint = self._fingerprint(items)
        previous = self.requests.get((tenant_id, request_id))
        if previous is not None and previous[0] != fingerprint:
            raise ValueError("request_id is already bound to a different fingerprint")
        replayed = previous is not None
        status = previous[1] if replayed else "received"
        self.requests[(tenant_id, request_id)] = (fingerprint, status, items)
        self.prepared.append((tenant_id, request_id, items))
        return RequestResult(request_id, fingerprint, status, replayed)

    def process_native_request(self, tenant_id, request_id, items):
        items = tuple(items)
        fingerprint = self._fingerprint(items)
        key = (tenant_id, request_id)
        stored_fingerprint, status, stored_items = self.requests[key]
        assert stored_fingerprint == fingerprint
        assert stored_items == items
        replayed = status == "completed"
        self.requests[key] = (fingerprint, "completed", items)
        self.processed.append((tenant_id, request_id, items))
        if not replayed:
            self.outbox_events.append(request_id)
        return RequestResult(request_id, fingerprint, "completed", replayed)

    def get_request_item_status(self, tenant_id, request_id, item_order):
        self.status_reads.append((tenant_id, request_id, item_order))
        fingerprint, status, items = self.requests[(tenant_id, request_id)]
        del fingerprint
        return SimpleNamespace(
            item_order=item_order,
            item_outcome=("quarantined" if items[item_order].disposition == "abstained"
                          else "duplicate" if items[item_order].disposition == "duplicate"
                          else "accepted" if status == "completed" else "pending"),
            reason_code=("parser_quarantine" if items[item_order].disposition == "abstained" else None),
        )

    @staticmethod
    def _fingerprint(items):
        assert all(isinstance(item, NativeRequestItem) for item in items)
        value = [{
            "item_order": item.item_order,
            "disposition": item.disposition,
            "source_id": item.source_id,
            "source_revision": item.source_revision,
            "source_sha256": item.source_sha256,
            "source_locator": item.source_locator,
            "import_intent": item.import_intent,
            "reason": item.quarantine_reason,
        } for item in items]
        return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _export(name: str) -> tuple[str, bytes]:
    path = FIXTURES / name / "conversations.json"
    return f"{name}/conversations.json", path.read_bytes()


def test_native_pipeline_uses_one_durable_request_for_items_and_replay():
    repository = NativeRequestRepository()
    first = _export("export-a")
    second = _export("export-b")

    only_a = import_native_exports([first], export_namespace="synthetic-e67-request",
                                 tenant_id="tenant", request_id="native-a",
                                 repository=repository, import_intent="eidos-67-fixture")
    both = import_native_exports([first, second], export_namespace="synthetic-e67-request",
                               tenant_id="tenant", request_id="native-a-b",
                               repository=repository, import_intent="eidos-67-fixture")
    replay = import_native_exports([first, second], export_namespace="synthetic-e67-request",
                                 tenant_id="tenant", request_id="native-a-b",
                                 repository=repository, import_intent="eidos-67-fixture")

    assert only_a.request.status == "completed"
    assert both.request.status == replay.request.status == "completed"
    assert replay.request.replayed
    assert len(repository.direct_imports) == 0
    assert len(repository.prepared) == 3 and len(repository.processed) == 3
    assert repository.outbox_events == ["native-a", "native-a-b"]
    assert [(item.item_order, item.item_outcome) for item in both.outcomes] == [
        (0, "accepted"), (1, "accepted")
    ]
    assert [item.source_id for item in both.outcomes] == [
        "chatgpt-native:synthetic-e67-request:conv-synthetic-a",
        "chatgpt-native:synthetic-e67-request:conv-synthetic-b",
    ]
    assert [item.source_sha256 for item in both.outcomes] == [
        sha256(first[1]).hexdigest(), sha256(second[1]).hexdigest()
    ]
    assert [item.source_locator for item in both.outcomes] == [
        "export-a/conversations.json#/0", "export-b/conversations.json#/0"
    ]
    assert both.request.fingerprint == replay.request.fingerprint
    assert repository.status_reads == [
        ("tenant", "native-a", 0),
        ("tenant", "native-a-b", 0), ("tenant", "native-a-b", 1),
        ("tenant", "native-a-b", 0), ("tenant", "native-a-b", 1),
    ]


def test_native_pipeline_rejects_changed_items_for_an_existing_request():
    repository = NativeRequestRepository()
    first = _export("export-a")
    second = _export("export-b")
    import_native_exports([first], export_namespace="synthetic-e67-request",
                        tenant_id="tenant", request_id="native-bound",
                        repository=repository, import_intent="eidos-67-fixture")

    with pytest.raises(ValueError, match="different fingerprint"):
        import_native_exports([first, second], export_namespace="synthetic-e67-request",
                            tenant_id="tenant", request_id="native-bound",
                            repository=repository, import_intent="eidos-67-fixture")


def test_native_abstention_is_persisted_as_durable_request_quarantine_and_replays():
    repository = NativeRequestRepository()
    accepted = _export("export-a")
    rejected_name, rejected_bytes = _export("export-b")
    rejected = json.loads(rejected_bytes)
    rejected[0]["mapping"]["msg-b-user"]["message"]["content"]["content_type"] = "image"
    rejected_bytes = json.dumps(rejected, separators=(",", ":")).encode("utf-8")

    exports = [
        accepted, (rejected_name, rejected_bytes)
    ]
    result = import_native_exports(exports, export_namespace="synthetic-e67-abstention",
                                 tenant_id="tenant", request_id="native-with-abstention",
                                 repository=repository, import_intent="eidos-67-fixture")
    replay = import_native_exports(exports, export_namespace="synthetic-e67-abstention",
                                 tenant_id="tenant", request_id="native-with-abstention",
                                 repository=repository, import_intent="eidos-67-fixture")

    assert len(result.outcomes) == 2
    assert replay.request.replayed and result.request.fingerprint == replay.request.fingerprint
    rejected_outcome = result.outcomes[1]
    assert rejected_outcome.disposition == "abstained"
    assert rejected_outcome.item_outcome == "quarantined"
    assert rejected_outcome.source_id == "chatgpt-native:synthetic-e67-abstention:conv-synthetic-b"
    assert rejected_outcome.source_revision == "1767312001.0"
    assert rejected_outcome.source_sha256 == sha256(rejected_bytes).hexdigest()
    assert rejected_outcome.source_locator == "export-b/conversations.json#/0"
    assert rejected_outcome.reason_code == "native_conversation_unsupported"
    assert repository.status_reads[-2:] == [
        ("tenant", "native-with-abstention", 0),
        ("tenant", "native-with-abstention", 1),
    ]
    assert repository.outbox_events == ["native-with-abstention"]


def test_native_duplicate_file_keeps_second_durable_request_alias_and_replays():
    repository = NativeRequestRepository()
    first = _export("export-a")
    second = ("second-copy/conversations.json", first[1])

    exports = [first, second]
    result = import_native_exports(exports, export_namespace="synthetic-e67-duplicate",
                                 tenant_id="tenant", request_id="native-duplicate-file",
                                 repository=repository, import_intent="eidos-67-fixture")
    replay = import_native_exports(exports, export_namespace="synthetic-e67-duplicate",
                                 tenant_id="tenant", request_id="native-duplicate-file",
                                 repository=repository, import_intent="eidos-67-fixture")

    assert len(result.outcomes) == 2
    alias = result.outcomes[1]
    assert alias.item_order == 1
    assert alias.disposition == "duplicate"
    assert alias.item_outcome == "duplicate"
    assert alias.source_id == "chatgpt-native:synthetic-e67-duplicate:conv-synthetic-a"
    assert alias.source_sha256 == sha256(second[1]).hexdigest()
    assert alias.source_locator == "second-copy/conversations.json#/0"
    assert [item.status for item in result.native_outcomes] == ["accepted", "duplicate"]
    assert result.native_outcomes[1].conversation is not None
    assert result.native_outcomes[1].conversation.provenance.source_locator == alias.source_locator
    assert replay.request.replayed
    assert result.request.fingerprint == replay.request.fingerprint
    assert repository.outbox_events == ["native-duplicate-file"]


def test_application_native_import_use_case_preserves_partial_content_reason_and_replay():
    repository = NativeRequestRepository()
    filename, original = _export("export-a")
    document = json.loads(original)
    document[0]["mapping"]["msg-a-user"]["message"]["content"]["parts"] = [
        "supported synthetic text", {"content_type": "image", "asset_pointer": "discarded"}
    ]
    payload = json.dumps(document, separators=(",", ":")).encode("utf-8")

    result = import_native_exports(
        [(filename, payload)], export_namespace="synthetic-application",
        tenant_id="tenant", request_id="application-native-mixed", repository=repository,
        import_intent="eidos-89-native-lifecycle",
    )
    replay = import_native_exports(
        [(filename, payload)], export_namespace="synthetic-application",
        tenant_id="tenant", request_id="application-native-mixed", repository=repository,
        import_intent="eidos-89-native-lifecycle",
    )

    assert result.request.status == "completed"
    assert replay.request.replayed
    assert result.request.fingerprint == replay.request.fingerprint
    assert result.outcomes[0].item_outcome == "accepted"
    assert result.outcomes[0].reason_code == "native_content_part_unsupported"
    assert result.outcomes[0].source_sha256 == sha256(payload).hexdigest()
    persisted_item = repository.prepared[-1][2][0]
    stored_unsupported = persisted_item.conversation.messages[0].content_parts[1]
    assert stored_unsupported["native_unsupported_reason_code"] == "native_content_part_unsupported"
    assert "asset_pointer" not in stored_unsupported
    assert repository.outbox_events == ["application-native-mixed"]


def test_application_delete_use_case_validates_native_alias_and_routes_to_source_delete():
    source_id = "chatgpt-native:synthetic-delete:conversation-a"
    imported = {
        "import_id": "import-a", "status": "accepted", "source_id": source_id,
        "source_revision": "revision-a", "identity_sha256": "identity-a",
        "conversation_id": "conversation-a",
    }
    item = {
        "item_order": 0, "item_status": "accepted", "native_disposition": "duplicate",
        "import_id": "import-a", "source_id": source_id, "source_revision": "revision-a",
        "identity_sha256": "identity-a", "source_sha256": "file-a", "source_locator": "a.json#/0",
    }

    class DeleteRepository:
        def __init__(self, selected_item, stored_import):
            self.selected_item = selected_item
            self.stored_import = stored_import
            self.deleted_source = None
            self.deleted_item = None

        def get_request(self, _tenant_id, _request_id):
            return {"items": [self.selected_item]}

        def get_request_import(self, _tenant_id, _request_id, _item_order):
            return self.stored_import

        def delete_source(self, tenant_id, selected_source_id, revision):
            self.deleted_source = (tenant_id, selected_source_id, revision)
            return True

        def delete_request_item(self, tenant_id, request_id, item_order):
            self.deleted_item = (tenant_id, request_id, item_order)
            return True

    stored = {"import": imported, "request_provenance": {
        "source_sha256": item["source_sha256"], "source_locator": item["source_locator"],
    }}
    repository = DeleteRepository(item, stored)
    assert delete_import_request_item(
        repository, tenant_id="tenant", request_id="request", item_order=0
    ) is True
    assert repository.deleted_source == ("tenant", source_id, "revision-a")
    assert repository.deleted_item is None

    conflict = DeleteRepository(item, {"import": {**imported, "identity_sha256": "different"},
                                       "request_provenance": stored["request_provenance"]})
    with pytest.raises(LookupError, match="request item not found"):
        delete_import_request_item(
            conflict, tenant_id="tenant", request_id="request", item_order=0
        )
    assert conflict.deleted_source is None
    assert conflict.deleted_item is None
