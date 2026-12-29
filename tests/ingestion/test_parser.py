import json
import pytest
from hashlib import sha256
from pathlib import Path


from eidos.hlm.resolver import (
    MUSIC_PREFERENCE,
    HLMExclusion,
    HLMResolution,
    resolve_native_catalog_utterance,
)
from eidos.ingestion import parse_native_exports

NATIVE_FIXTURES = Path(__file__).parent / "fixtures" / "native_chatgpt"


def test_native_multijson_preserves_selected_branch_ids_times_and_file_hashes():
    first_path = NATIVE_FIXTURES / "export-a" / "conversations.json"
    second_path = NATIVE_FIXTURES / "export-b" / "conversations.json"
    batch = parse_native_exports([
        ("export-a/conversations.json", first_path.read_bytes()),
        ("export-b/conversations.json", second_path.read_bytes()),
    ], export_namespace="synthetic-request-67", import_intent="eidos-67-native-fixture")

    accepted = batch.conversations
    assert [conversation.conversation_id for conversation in accepted] == [
        "conv-synthetic-a", "conv-synthetic-b"
    ]
    assert batch.file_count == 2 and batch.conversation_item_count == 2
    assert batch.accepted_count == 2 and batch.duplicate_count == batch.abstained_count == 0
    assert batch.outcome_count == batch.accepted_count + batch.duplicate_count + batch.abstained_count
    same_text = [message for conversation in accepted for message in conversation.messages
                 if any(part.get("text") == "same invented text" for part in message.content_parts)]
    assert [message.source_message_id for message in same_text] == ["msg-a-user", "msg-b-user"]
    first = accepted[0]
    assert [message.source_message_id for message in first.messages] == [
        "msg-a-user", "msg-a-selected", "msg-a-unknown-time"
    ]
    assert first.messages[1].content_parts[1]["text"] == "second ordered part"
    selected_part = first.messages[1].content_parts[0]
    assert selected_part["native_node_id"] == "msg-a-selected"
    assert selected_part["native_parent_node_id"] == "msg-a-user"
    assert selected_part["native_child_node_ids"] == ["msg-a-unknown-time"]
    assert selected_part["native_selected_branch_node_ids"] == [
        "msg-a-user", "msg-a-selected", "msg-a-unknown-time"
    ]
    assert selected_part["native_current_node_id"] == "msg-a-unknown-time"
    assert selected_part["source_offsets_available"] is False
    assert first.messages[1].locator.endswith("/mapping/msg-a-selected/message")
    assert first.messages[0].role == "user"
    assert first.messages[1].role == "assistant"
    assert first.messages[0].source_time_original == "1767225601.0"
    assert first.messages[0].source_time_zone == "UTC"
    assert first.messages[-1].source_time_original is None
    assert first.messages[-1].source_time_utc is None
    assert first.messages[0].source_time_utc == "2026-01-01T00:00:01Z"
    assert all("start" not in part and "end" not in part for message in first.messages
               for part in message.content_parts)
    assert first.provenance.source_id == "chatgpt-native:synthetic-request-67:conv-synthetic-a"
    assert accepted[1].provenance.source_id == "chatgpt-native:synthetic-request-67:conv-synthetic-b"
    assert first.provenance.source_locator == "export-a/conversations.json#/0"
    assert first.provenance.source_sha256_utf8 == sha256(first_path.read_bytes()).hexdigest()
    assert accepted[1].provenance.source_sha256_utf8 == sha256(second_path.read_bytes()).hexdigest()
    assert batch.outcomes[0].file_id == "export-a/conversations.json"
    assert batch.outcomes[0].conversation_id == first.conversation_id
    assert batch.outcomes[0].export_namespace == batch.export_namespace == "synthetic-request-67"
    assert batch.outcomes[0].source_created_time_utc == "2026-01-01T00:00:00Z"
    assert batch.outcomes[0].source_updated_time_original == "1767225603.0"
    assert batch.outcomes[0].source_updated_time_utc == "2026-01-01T00:00:03Z"
    by_item_identity = {conversation.provenance.source_id: conversation for conversation in accepted}
    del by_item_identity[first.provenance.source_id]
    assert tuple(conversation.conversation_id for conversation in by_item_identity.values()) == (
        "conv-synthetic-b",
    )


def test_native_export_a_derives_missing_children_and_preserves_selected_text_evidence():
    document = json.loads((NATIVE_FIXTURES / "export-a" / "conversations.json").read_bytes())
    for node in document[0]["mapping"].values():
        node.pop("children", None)
    payload = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    batch = parse_native_exports(
        [("export-a/conversations.json", payload)],
        export_namespace="eidos-91-selected-branch",
        import_intent="eidos-91-native-children",
    )

    assert batch.accepted_count == 1
    assert batch.abstained_count == 0
    conversation = batch.conversations[0]
    assert conversation.conversation_id == "conv-synthetic-a"
    assert [message.source_message_id for message in conversation.messages] == [
        "msg-a-user", "msg-a-selected", "msg-a-unknown-time"
    ]
    assert conversation.messages[0].content_parts[0]["native_child_node_ids"] == [
        "msg-a-old", "msg-a-selected"
    ]
    span = next(item for item in conversation.evidence_spans if item.source_message_id == "msg-a-user")
    assert span.evidence_id == "native-evidence:conv-synthetic-a:msg-a-user:part:0"
    assert span.text == "same invented text"
    assert span.start == 0 and span.end == len("same invented text")


def test_native_missing_children_fails_closed_for_unknown_parent_and_cycle():
    original = json.loads((NATIVE_FIXTURES / "export-a" / "conversations.json").read_bytes())
    for mutation in ("unknown-parent", "cycle"):
        document = json.loads(json.dumps(original))
        for node in document[0]["mapping"].values():
            node.pop("children", None)
        if mutation == "unknown-parent":
            document[0]["mapping"]["msg-a-selected"]["parent"] = "missing-parent"
        else:
            document[0]["mapping"]["root-a"]["parent"] = "msg-a-user"
        payload = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

        batch = parse_native_exports(
            [(f"synthetic/{mutation}.json", payload)],
            export_namespace=f"eidos-91-{mutation}",
            import_intent="eidos-91-native-children",
        )

        assert batch.accepted_count == 0
        assert batch.conversations == ()
        assert batch.abstained_count == 1
        assert batch.outcomes[0].reason_code == "native_conversation_unsupported"


def test_native_mixed_text_and_unsupported_part_keeps_selected_branch_and_only_supported_evidence():
    document = json.loads((NATIVE_FIXTURES / "export-a" / "conversations.json").read_bytes())
    document[0]["mapping"]["msg-a-user"]["message"]["content"]["parts"] = [
        "I enjoy listening to music.",
        {"content_type": "image", "asset_pointer": "invented-image-asset"},
    ]
    document[0]["mapping"]["msg-a-unknown-time"]["message"]["content"]["parts"] = [""]
    payload = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    batch = parse_native_exports(
        [("synthetic/mixed-parts.json", payload)],
        export_namespace="eidos-89-mixed-parts",
        import_intent="eidos-89-native-lifecycle",
    )

    assert batch.accepted_count == 1
    assert batch.abstained_count == 0
    assert batch.outcomes[0].reason_code == "native_content_part_unsupported"
    conversation = batch.conversations[0]
    assert conversation.conversation_id == "conv-synthetic-a"
    assert [message.source_message_id for message in conversation.messages] == [
        "msg-a-user", "msg-a-selected", "msg-a-unknown-time"
    ]
    assert conversation.messages[1].content_parts[0]["native_parent_node_id"] == "msg-a-user"
    assert conversation.messages[-1].content_parts[0]["native_current_node_id"] == "msg-a-unknown-time"
    assert conversation.messages[-1].content_parts[0]["native_selected_branch_node_ids"] == [
        "msg-a-user", "msg-a-selected", "msg-a-unknown-time"
    ]
    assert conversation.messages[0].content_parts[0]["text"] == "I enjoy listening to music."
    unsupported_part = conversation.messages[0].content_parts[1]
    assert unsupported_part["type"] == "unsupported"
    assert unsupported_part["native_unsupported_reason_code"] == "native_content_part_unsupported"
    assert "asset_pointer" not in unsupported_part
    assert len(conversation.evidence_spans) == 1
    span = conversation.evidence_spans[0]
    assert (span.source_message_id, span.content_part_id, span.text) == (
        "msg-a-user", "msg-a-user:part:0", "I enjoy listening to music."
    )
    assert span.start == 0 and span.end == len(span.text)
    assert all(evidence.content_part_id != "msg-a-user:part:1"
               for evidence in conversation.evidence_spans)


def test_native_multimodal_text_keeps_text_evidence_and_abstains_from_media_part():
    document = json.loads((NATIVE_FIXTURES / "export-a" / "conversations.json").read_bytes())
    content = document[0]["mapping"]["msg-a-user"]["message"]["content"]
    content["content_type"] = "multimodal_text"
    content["parts"] = [
        "I enjoy listening to music.",
        {"content_type": "image", "asset_pointer": "invented-image-asset"},
    ]
    payload = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    batch = parse_native_exports(
        [("synthetic/multimodal-parts.json", payload)],
        export_namespace="eidos-101-multimodal-parts",
        import_intent="eidos-101-native-local",
    )

    assert batch.accepted_count == 1
    assert batch.abstained_count == 0
    assert batch.outcomes[0].reason_code == "native_content_part_unsupported"
    conversation = batch.conversations[0]
    assert [span.text for span in conversation.evidence_spans if span.source_message_id == "msg-a-user"] == [
        "I enjoy listening to music."
    ]
    assert conversation.messages[0].content_parts[1]["type"] == "unsupported"
    assert "asset_pointer" not in conversation.messages[0].content_parts[1]


@pytest.mark.parametrize("kind", ["thoughts", "reasoning_recap", "unknown_future_content"])
def test_native_opaque_assistant_envelope_preserves_later_user_text_and_lineage(kind):
    document = json.loads((NATIVE_FIXTURES / "export-a" / "conversations.json").read_bytes())
    opaque = "synthetic-not-for-evidence"
    document[0]["mapping"]["msg-a-user"]["message"]["content"]["parts"] = ["I enjoy listening to music."]
    message = document[0]["mapping"]["msg-a-selected"]["message"]
    message["content"] = {"content_type": kind, "parts": [opaque], "thoughts": [{"content": opaque}]}
    document[0]["mapping"]["msg-a-unknown-time"]["message"]["content"]["parts"] = ["Later user text."]
    batch = parse_native_exports([("synthetic/opaque.json", json.dumps(document).encode())],
        export_namespace="synthetic-opaque", import_intent="synthetic-opaque")
    assert batch.accepted_count == 1
    assert batch.outcomes[0].reason_code == "native_content_part_unsupported"
    conversation = batch.conversations[0]
    assert [m.source_message_id for m in conversation.messages] == ["msg-a-user", "msg-a-selected", "msg-a-unknown-time"]
    part = conversation.messages[1].content_parts[0]
    assert part["type"] == "unsupported"
    assert part["native_node_id"] == "msg-a-selected"
    assert part["native_parent_node_id"] == "msg-a-user"
    assert part["native_content_type"] == (kind if kind in {"thoughts", "reasoning_recap"} else "unknown")
    assert "text" not in part and "thoughts" not in part
    assert all(opaque not in span.text for span in conversation.evidence_spans)
    assert [span.text for span in conversation.evidence_spans] == ["I enjoy listening to music.", "Later user text."]
    assert all(opaque not in repr(m.content_parts) for m in conversation.messages)


def test_native_user_media_only_part_does_not_discard_other_valid_user_text():
    document = json.loads((NATIVE_FIXTURES / "export-a" / "conversations.json").read_bytes())
    document[0]["mapping"]["msg-a-user"]["message"]["content"] = {
        "content_type": "image", "parts": [{"asset_pointer": "synthetic-media"}]}
    document[0]["mapping"]["msg-a-unknown-time"]["message"]["content"]["parts"] = ["Later user text."]
    batch = parse_native_exports([("synthetic/mixed-envelope.json", json.dumps(document).encode())],
        export_namespace="synthetic-mixed-envelope", import_intent="synthetic-mixed-envelope")
    assert batch.accepted_count == 1
    assert [span.text for span in batch.conversations[0].evidence_spans] == ["Later user text."]
    assert batch.conversations[0].messages[0].content_parts[0]["type"] == "unsupported"
    assert "asset_pointer" not in batch.conversations[0].messages[0].content_parts[0]


def test_native_media_only_multimodal_envelope_remains_unsupported():
    document = json.loads((NATIVE_FIXTURES / "export-a" / "conversations.json").read_bytes())
    content = document[0]["mapping"]["msg-a-user"]["message"]["content"]
    content["content_type"] = "multimodal_text"
    content["parts"] = [{"content_type": "image", "asset_pointer": "invented-image-asset"}]
    document[0]["mapping"]["msg-a-unknown-time"]["message"]["content"]["parts"] = [""]
    payload = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    batch = parse_native_exports(
        [("synthetic/media-only.json", payload)],
        export_namespace="eidos-101-media-only",
        import_intent="eidos-101-native-local",
    )

    assert batch.accepted_count == 0
    assert batch.abstained_count == 1
    assert batch.outcomes[0].reason_code == "native_conversation_unsupported"


def test_native_user_utterance_has_stable_evidence_id_and_exact_text_span():
    path = NATIVE_FIXTURES / "export-a" / "conversations.json"
    document = json.loads(path.read_bytes())
    utterance = "I enjoy listening to music."
    document[0]["mapping"]["msg-a-user"]["message"]["content"]["parts"] = [utterance]
    document[0]["mapping"]["msg-a-unknown-time"]["message"]["content"]["parts"] = [""]
    payload = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    batch = parse_native_exports(
        [("synthetic-native/conversations.json", payload)],
        export_namespace="e77-approved-synthetic",
        import_intent="eidos-77-native-utterance",
    )

    assert batch.accepted_count == 1
    conversation = batch.conversations[0]
    assert len(conversation.evidence_spans) == 1
    assert conversation.messages[0].content_parts[0]["source_offsets_available"] is False
    span = conversation.evidence_spans[0]
    assert span.evidence_id == "native-evidence:conv-synthetic-a:msg-a-user:part:0"
    assert span.source_message_id == "msg-a-user"
    assert span.content_part_id == "msg-a-user:part:0"
    assert span.start == 0 and span.end == len(utterance)
    assert span.text == utterance
    assert span.sha256_utf8 == sha256(utterance.encode("utf-8")).hexdigest()
    mapped = resolve_native_catalog_utterance(span.evidence_id, "user", span.text)
    assert isinstance(mapped, HLMResolution)
    assert mapped.evidence_id == span.evidence_id
    assert mapped.decision == "mapped" and mapped.concept_id == MUSIC_PREFERENCE


def test_native_unsupported_user_evidence_abstains_and_non_user_is_excluded():
    evidence_id = "native-evidence:synthetic-conversation:synthetic-message:part:0"
    abstained = resolve_native_catalog_utterance(evidence_id, "user", "I enjoy the moon.")
    assert isinstance(abstained, HLMResolution)
    assert abstained.evidence_id == evidence_id
    assert abstained.decision == "abstain" and abstained.concept_id is None
    assert abstained.reason_code == "unsupported"

    excluded = resolve_native_catalog_utterance(evidence_id, "assistant", "I enjoy listening to music.")
    assert isinstance(excluded, HLMExclusion)
    assert excluded.evidence_id == evidence_id
    assert excluded.reason_code == "non_user_authored"


def test_native_blank_user_part_has_no_evidence_span():
    path = NATIVE_FIXTURES / "export-a" / "conversations.json"
    document = json.loads(path.read_bytes())
    document[0]["mapping"]["msg-a-user"]["message"]["content"]["parts"] = ["  \n  "]
    document[0]["mapping"]["msg-a-unknown-time"]["message"]["content"]["parts"] = [""]
    payload = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    batch = parse_native_exports(
        [("synthetic-native/blank.json", payload)],
        export_namespace="e77-approved-synthetic",
        import_intent="eidos-77-native-utterance",
    )

    assert batch.accepted_count == 1
    assert batch.conversations[0].evidence_spans == ()


def test_native_overlapping_export_replays_only_verified_conversation_identity():
    path = NATIVE_FIXTURES / "export-a" / "conversations.json"
    payload = path.read_bytes()
    overlapping_payload = json.dumps(json.loads(payload), indent=2, ensure_ascii=False).encode("utf-8")
    batch = parse_native_exports([
        ("first/conversations.json", payload),
        ("second/conversations.json", overlapping_payload),
    ], export_namespace="synthetic-overlap-67")
    assert batch.accepted_count == 1 and batch.duplicate_count == 1
    assert batch.abstained_count == 0 and len(batch.conversations) == 1
    assert batch.outcomes[0].status == "accepted"
    assert batch.outcomes[1].status == "duplicate"
    assert batch.outcomes[1].reason_code == "verified_native_identity_replay"
    assert batch.outcomes[0].source_sha256_utf8 != batch.outcomes[1].source_sha256_utf8
    assert batch.outcome_count == batch.accepted_count + batch.duplicate_count + batch.abstained_count

    changed = json.loads(payload)
    changed[0]["mapping"]["msg-a-selected"]["message"]["content"]["parts"][0] = "changed bytes"
    conflict = parse_native_exports([
        ("first/conversations.json", payload),
        ("changed/conversations.json", json.dumps(changed, separators=(",", ":")).encode()),
    ], export_namespace="synthetic-overlap-conflict-67")
    assert conflict.conversations == ()
    assert conflict.accepted_count == conflict.duplicate_count == 0
    assert conflict.abstained_count == 2
    assert all(outcome.reason_code == "native_identity_conflict" for outcome in conflict.outcomes)
    other_namespace = parse_native_exports(
        [("first/conversations.json", payload)], export_namespace="different-request-67")
    assert other_namespace.conversations[0].provenance.source_id != batch.conversations[0].provenance.source_id


def test_native_unsupported_and_malformed_files_abstain_with_reconciled_counts():
    path = NATIVE_FIXTURES / "export-b" / "conversations.json"
    unsupported = json.loads(path.read_bytes())
    unsupported[0]["mapping"]["msg-b-user"]["message"]["content"]["content_type"] = "image"
    batch = parse_native_exports([
        ("unsupported/conversations.json", json.dumps(unsupported).encode()),
        ("malformed/conversations.json", b"{not-json"),
    ], export_namespace="synthetic-abstention-67")
    assert batch.conversations == ()
    assert batch.file_count == 2
    assert batch.conversation_item_count == 1
    assert batch.accepted_count == batch.duplicate_count == 0
    assert batch.abstained_count == 2
    assert [outcome.reason_code for outcome in batch.outcomes] == [
        "native_conversation_unsupported", "native_json_invalid"
    ]
    assert batch.outcome_count == batch.accepted_count + batch.duplicate_count + batch.abstained_count
