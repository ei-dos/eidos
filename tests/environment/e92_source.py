"""Existing owner-approved E92 synthetic data; no personal input."""
import hashlib
import json

def authored_control_export() -> tuple[bytes, bytes]:
    """Build PM-approved local-only source bytes and an immutable rights manifest."""
    phrases = (
        "저는 순서를 조절할 수 있어서 이 방식이 좋아요.",
        "저는 음량을 조절할 수 있어서 이 환경이 안 좋아요.",
        "\"저는 음량을 조절할 수 있어서 이 환경이 좋아요.\"",
        "저는 음량을 조절할 수 있어서 이 환경이 좋은 것 같아요.",
    )
    conversations = []
    for index, phrase in enumerate(phrases):
        node_id = f"e92-user-node-{index}"
        conversations.append({
            "id": f"eidos-authored-e92-control-{index}",
            "create_time": 1767657600.0 + index,
            "update_time": 1767657601.0 + index,
            "current_node": node_id,
            "mapping": {
                "root": {"id": "root", "message": None, "parent": None,
                         "children": [node_id]},
                node_id: {
                    "id": node_id, "parent": "root", "children": [],
                    "message": {
                        "id": f"e92-user-message-{index}",
                        "author": {"role": "user"},
                        "create_time": 1767657600.0 + index,
                        "content": {"content_type": "text", "parts": [phrase]},
                    },
                },
            },
        })
    source_bytes = json.dumps(
        conversations, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    manifest = {
        "manifest_version": "eidos-native-span-rights-e92-v1",
        "source_owner": "EIDOS",
        "dataset_kind": "authored_synthetic_nonpersonal",
        "scope": "local_tests_only",
        "operations": ["local_read", "transform", "embed", "index", "query", "rebuild", "delete"],
        "sources": [{"path": "e92-control-preference.json", "sha256": source_sha256}],
    }
    manifest_bytes = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    assert source_sha256 == "76b11d8b7d1c60ff60b754c504e0ad868febcbf0445a606cabe3f92b18cb1279"
    assert hashlib.sha256(manifest_bytes).hexdigest() == (
        "de6580d5e21e5ec4ace365f98a50b46f3b25a5c4db775b3ebeccd8694aefd703"
    )
    return source_bytes, manifest_bytes
