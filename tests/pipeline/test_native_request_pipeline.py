from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from eidos.pipeline import run_native_pipeline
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

    def prepare_native_request(self, tenant_id, request_id, conversations):
        items = tuple(conversations)
        fingerprint = self._fingerprint(items)
        previous = self.requests.get((tenant_id, request_id))
        if previous is not None and previous[0] != fingerprint:
            raise ValueError("request_id is already bound to a different fingerprint")
        replayed = previous is not None
        status = previous[1] if replayed else "received"
        self.requests[(tenant_id, request_id)] = (fingerprint, status, items)
        self.prepared.append((tenant_id, request_id, items))
        return RequestResult(request_id, fingerprint, status, replayed)

    def process_native_request(self, tenant_id, request_id, conversations):
        items = tuple(conversations)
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
            item_outcome="accepted" if status == "completed" else "pending",
            reason_code=None,
        )

    @staticmethod
    def _fingerprint(items):
        value = [{
            "source_id": item.provenance.source_id,
            "source_revision": item.provenance.source_revision,
            "source_sha256": item.provenance.source_sha256_utf8,
            "source_locator": item.provenance.source_locator,
            "import_intent": item.provenance.import_intent,
        } for item in items]
        return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _export(name: str) -> tuple[str, bytes]:
    path = FIXTURES / name / "conversations.json"
    return f"{name}/conversations.json", path.read_bytes()


def test_native_pipeline_uses_one_durable_request_for_items_and_replay():
    repository = NativeRequestRepository()
    first = _export("export-a")
    second = _export("export-b")

    only_a = run_native_pipeline([first], export_namespace="synthetic-e67-request",
                                 tenant_id="tenant", request_id="native-a",
                                 repository=repository, import_intent="eidos-67-fixture")
    both = run_native_pipeline([first, second], export_namespace="synthetic-e67-request",
                               tenant_id="tenant", request_id="native-a-b",
                               repository=repository, import_intent="eidos-67-fixture")
    replay = run_native_pipeline([first, second], export_namespace="synthetic-e67-request",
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
    run_native_pipeline([first], export_namespace="synthetic-e67-request",
                        tenant_id="tenant", request_id="native-bound",
                        repository=repository, import_intent="eidos-67-fixture")

    with pytest.raises(ValueError, match="different fingerprint"):
        run_native_pipeline([first, second], export_namespace="synthetic-e67-request",
                            tenant_id="tenant", request_id="native-bound",
                            repository=repository, import_intent="eidos-67-fixture")
