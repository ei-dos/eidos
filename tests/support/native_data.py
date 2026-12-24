"""Native export data and shared production-item adapters for storage regression."""
import json
from eidos.application.native_import import prepare_native_export_items
from eidos.storage.repositories.common import _prepare_native_request_items, _request_fingerprint

NAMESPACE = "eidos-native-regression-v1"


def native_payload(conversation_id="native-regression", *, utterance="저는 순서를 조절할 수 있어서 이 방식이 좋아요.", timestamp=1767657600.0):
    message_id = conversation_id + "-user"
    node = "node-" + message_id
    return json.dumps([{"id":conversation_id,"create_time":1767657600.0,"update_time":1767657601.0,
        "current_node":node,"mapping":{"root":{"id":"root","message":None,"parent":None,"children":[node]},
        node:{"id":node,"parent":"root","children":[],"message":{"id":message_id,
        "author":{"role":"user"},"create_time":timestamp,"content":{"content_type":"text","parts":[utterance]}}}}}],
        ensure_ascii=False,separators=(",",":")).encode()


def request_items(payloads, import_intents=None):
    if import_intents and len(set(import_intents)) != 1:
        raise ValueError("Native requests use one approved import intent")
    _, items = prepare_native_export_items([(f"native-test-{i}.json", payload) for i,payload in enumerate(payloads)],
        export_namespace=NAMESPACE, import_intent=import_intents[0] if import_intents else "native-export")
    return items


def native_conversation(payload):
    return request_items([payload])[0].conversation


def prepare(repo, tenant, req, payloads, *, import_intents=None):
    return repo.prepare_native_request(tenant, req, request_items(payloads, import_intents))


def process(repo, tenant, req, payloads, *, import_intents=None):
    return repo.process_native_request(tenant, req, request_items(payloads, import_intents))


def claim(repo, tenant, req, payloads, *, import_intents=None, lease_seconds=60):
    items = _prepare_native_request_items(request_items(payloads, import_intents))
    return repo._claim_import_job(tenant, req, items, _request_fingerprint(items), lease_seconds)


def finalize(repo, tenant, req, payloads, lease_token, *, import_intents=None):
    items = _prepare_native_request_items(request_items(payloads, import_intents))
    return repo._finalize_import_job(tenant, req, items, _request_fingerprint(items), lease_token)
