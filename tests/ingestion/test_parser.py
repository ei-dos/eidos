import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from eidos.hlm.resolver import (
    MUSIC_PREFERENCE,
    HLMExclusion,
    HLMResolution,
    resolve_native_catalog_utterance,
)
from eidos.ingestion import (
    ContractError,
    EvidenceSpan,
    parse_document,
    parse_documents,
    parse_native_exports,
    validate_evidence_span,
)
from eidos.application.diagnostics.fixture_import import import_fixture_documents
from eidos.cli_output import serialize_result
from eidos.storage import ImportResult, QuarantineResult

FIXTURE = Path(__file__).parents[1] / "fixtures" / "m1_synthetic.json"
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


def _document(*, messages=None, source=None):
    return {
        "contract_version": "m1",
        "conversation_id": "conversation-1",
        "source": source or {
            "source_id": "source-1",
            "revision": "1",
            "kind": "synthetic_fixture",
            "locator": "fixture.json",
        },
        "messages": messages if messages is not None else [
            {
                "source_message_id": "message-1",
                "order": 0,
                "role": "user",
                "locator": "messages/0",
                "source_time": None,
                "source_time_zone": None,
                "content_parts": [{
                    "content_part_id": "message-1-part-1", "type": "text", "text": "same text"
                }],
            }
        ],
        "evidence_spans": [],
    }


def _bytes(document):
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _m2_fixture_document():
    document = json.loads(FIXTURE.read_bytes())
    document["contract_version"] = "m2"
    document["source"]["source_id"] = "synthetic:m2-canonical"
    document["source"]["revision"] = "m2-1"
    return document


def test_fixture_preserves_canonical_messages_lineage_and_exact_source_digest():
    raw = FIXTURE.read_bytes()
    result = parse_document(raw, import_intent="m1-acceptance")

    assert result.conversation_id == "C1"
    assert result.provenance.source_id == "synthetic:canonical-conversation"
    assert result.provenance.source_revision == "1"
    assert result.provenance.source_sha256_utf8 == sha256(raw).hexdigest()
    assert result.provenance.import_intent == "m1-acceptance"
    assert [message.source_message_id for message in result.messages] == ["M1", "M2", "M3", "M4", "M5"]
    assert [message.role for message in result.messages] == ["user", "user", "user", "user", "assistant"]
    assert [message.content_parts[0]["content_part_id"] for message in result.messages] == [
        "M1-P1", "M2-P1", "M3-P1", "M4-P1", "M5-P1"
    ]
    assert [message.content_parts[0]["text"] for message in result.messages] == [
        "음악을 좋아해. 데이터 엔지니어가 되고 싶어.",
        "음악을 좋아해.",
        "좋아.",
        "음악을 좋아해.",
        "운동을 좋아하는군요.",
    ]
    assert [message.source_time_utc for message in result.messages] == [
        "2026-01-01T09:00:00Z",
        "2026-01-02T09:00:00Z",
        "2026-01-02T10:00:00Z",
        None,
        "2026-01-02T11:00:00Z",
    ]

    assert [span.evidence_id for span in result.evidence_spans] == ["E1", "E2", "E3", "E4", "E5"]
    assert [(span.source_message_id, span.content_part_id, span.start, span.end, span.text)
            for span in result.evidence_spans] == [
        ("M1", "M1-P1", 0, 8, "음악을 좋아해."),
        ("M1", "M1-P1", 9, 25, "데이터 엔지니어가 되고 싶어."),
        ("M2", "M2-P1", 0, 8, "음악을 좋아해."),
        ("M3", "M3-P1", 0, 3, "좋아."),
        ("M4", "M4-P1", 0, 8, "음악을 좋아해."),
    ]
    assert [span.sha256_utf8 for span in result.evidence_spans] == [
        "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350",
        "5f7a81bdbc1f31a58159d87f91b4071e792753e147412502614cdb90e944248b",
        "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350",
        "efd74d1b23b20a8832dbc931758efb4767593923e34eb9fd31d67a80736c91de",
        "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350",
    ]
    assert result.quarantined_evidence == ()


def test_m1_fixture_contract_and_parser_versions_remain_unchanged():
    result = parse_document(FIXTURE.read_bytes())
    assert result.provenance.contract_version == "m1"
    assert result.provenance.parser_version == "m1.1"


def test_m2_fixture_preserves_lineage_and_requires_explicit_unknown_time():
    payload = _bytes(_m2_fixture_document())
    result = parse_document(payload)

    assert result.provenance.contract_version == "m2"
    assert result.provenance.parser_version == "m2.0"
    assert result.provenance.source_id == "synthetic:m2-canonical"
    assert result.provenance.source_revision == "m2-1"
    assert result.provenance.source_sha256_utf8 == sha256(payload).hexdigest()
    assert [(item.source_message_id, item.order, item.role, item.locator) for item in result.messages] == [
        ("M1", 0, "user", "C1/M1"),
        ("M2", 1, "user", "C1/M2"),
        ("M3", 2, "user", "C1/M3"),
        ("M4", 3, "user", "C1/M4"),
        ("M5", 4, "assistant", "C1/M5"),
    ]
    assert result.messages[3].source_time_original is None
    assert result.messages[3].source_time_zone is None
    assert result.messages[3].source_time_utc is None
    assert [item.evidence_id for item in result.evidence_spans] == ["E1", "E2", "E3", "E4", "E5"]
    assert all(item.content_part_id == f"{item.source_message_id}-P1" for item in result.evidence_spans)
    assert result.quarantined_evidence == ()


@pytest.mark.parametrize(
    "mutate,expected_path",
    [
        (lambda d: d["messages"][0].pop("source_time"), "messages.0.source_time"),
        (lambda d: d["messages"][0].pop("source_time_zone"), "messages.0.source_time_zone"),
        (lambda d: d["messages"][0].update(source_time=123), "messages.0.source_time"),
        (lambda d: d["messages"][0].update(order=True), "messages.0.order"),
        (lambda d: d["messages"][0].update(order=-1), "messages.0.order"),
        (lambda d: d["messages"][0]["content_parts"][0].update(type="image"),
         "messages.0.content_parts.0.type"),
    ],
)
def test_m2_strict_validation_reports_field_paths(mutate, expected_path):
    document = _m2_fixture_document()
    mutate(document)

    with pytest.raises(ContractError) as error:
        parse_document(_bytes(document))

    assert error.value.field_path == expected_path
    assert expected_path in str(error.value)


def test_m2_validation_failure_is_quarantined_with_source_identity_and_field_path():
    document = _m2_fixture_document()
    del document["messages"][3]["source_time"]
    payload = _bytes(document)

    accepted, quarantined = parse_documents([payload])

    assert accepted == ()
    assert len(quarantined) == 1
    assert quarantined[0].source_id == "synthetic:m2-canonical"
    assert quarantined[0].source_revision == "m2-1"
    assert quarantined[0].source_sha256_utf8 == sha256(payload).hexdigest()
    assert "messages.3.source_time" in quarantined[0].reason


@pytest.mark.parametrize(
    "timestamp,zone,expected_path,expected_utc",
    [
        ("2026-06-01T12:00:00-04:00", None, "", "2026-06-01T16:00:00Z"),
        ("2026-01-02T15:04:05", "America/Los_Angeles", "", "2026-01-02T23:04:05Z"),
        ("2026-06-01T12:00:00", "Mars/Olympus", "messages.0.source_time_zone", None),
        ("2026-11-01T01:30:00", "America/New_York", "messages.0.source_time", None),
        ("2026-03-08T02:30:00", "America/New_York", "messages.0.source_time", None),
    ],
)
def test_m2_time_normalization_and_field_paths(timestamp, zone, expected_path, expected_utc):
    document = _m2_fixture_document()
    document["messages"][0]["source_time"] = timestamp
    document["messages"][0]["source_time_zone"] = zone
    if expected_path:
        with pytest.raises(ContractError) as error:
            parse_document(_bytes(document))
        assert error.value.field_path == expected_path
        return

    message = parse_document(_bytes(document)).messages[0]
    assert message.source_time_original == timestamp
    assert message.source_time_zone == zone
    assert message.source_time_utc == expected_utc


def test_m2_semantically_invalid_or_assistant_evidence_is_quarantined_from_acceptance():
    document = _m2_fixture_document()
    document["evidence_spans"].extend([
        {
            "evidence_id": "E-bad-digest", "source_message_id": "M1", "content_part_id": "M1-P1",
            "start": 0, "end": 8, "text": "음악을 좋아해.", "sha256_utf8": "0" * 64,
        },
        {
            "evidence_id": "E-assistant", "source_message_id": "M5", "content_part_id": "M5-P1",
            "start": 0, "end": len("운동을 좋아하는군요."), "text": "운동을 좋아하는군요.",
            "sha256_utf8": sha256("운동을 좋아하는군요.".encode("utf-8")).hexdigest(),
        },
    ])

    result = parse_document(_bytes(document))

    assert [item.evidence_id for item in result.evidence_spans] == ["E1", "E2", "E3", "E4", "E5"]
    reasons = {item.evidence_id: item.reason for item in result.quarantined_evidence}
    assert "digest" in reasons["E-bad-digest"]
    assert "non-user" in reasons["E-assistant"]


def test_m2_preserves_additional_typed_content_part_attributes():
    document = _m2_fixture_document()
    document["messages"][0]["content_parts"][0]["provider_annotation"] = {"format": "plain"}

    part = parse_document(_bytes(document)).messages[0].content_parts[0]

    assert part["provider_annotation"] == {"format": "plain"}


def test_pipeline_cli_validation_summary_is_versioned_for_m2_and_keeps_m1_shape():
    class RepositoryStub:
        def import_conversation(self, tenant_id, conversation):
            return ImportResult(uuid4(), "accepted", False)

        def persist_parser_quarantines(self, tenant_id, records):
            return tuple(QuarantineResult(uuid4(), "stored", False) for _ in records)

    repository = RepositoryStub()
    valid_m2 = _m2_fixture_document()
    valid_m2_payload = _bytes(valid_m2)
    valid_output = serialize_result(
        import_fixture_documents([valid_m2_payload], tenant_id="tenant", repository=repository)
    )
    valid_row = valid_output["imports"][0]
    assert valid_row["validation_decision"] == "valid"
    assert valid_row["contract_version"] == "m2"
    assert valid_row["parser_version"] == "m2.0"
    assert valid_row["validation_reason"] is None

    invalid_m2 = _m2_fixture_document()
    invalid_m2["source"]["source_id"] = "synthetic:m2-missing-time"
    del invalid_m2["messages"][3]["source_time"]
    invalid_output = serialize_result(
        import_fixture_documents([_bytes(invalid_m2)], tenant_id="tenant", repository=repository)
    )
    invalid_row = invalid_output["quarantined"][0]
    assert invalid_row["validation_decision"] == "quarantined"
    assert invalid_row["contract_version"] == "m2"
    assert invalid_row["parser_version"] == "m2.0"
    assert "messages.3.source_time" in invalid_row["validation_reason"]

    unsupported = _m2_fixture_document()
    unsupported["contract_version"] = "m9"
    unsupported_output = serialize_result(
        import_fixture_documents([_bytes(unsupported)], tenant_id="tenant", repository=repository)
    )
    unsupported_row = unsupported_output["quarantined"][0]
    assert unsupported_row["validation_decision"] == "quarantined"
    assert unsupported_row["contract_version"] is None
    assert unsupported_row["parser_version"] is None

    non_bytes_output = serialize_result(
        import_fixture_documents(["not bytes"], tenant_id="tenant", repository=repository)
    )
    non_bytes_row = non_bytes_output["quarantined"][0]
    assert non_bytes_row["validation_decision"] == "quarantined"
    assert non_bytes_row["contract_version"] is None
    assert non_bytes_row["parser_version"] is None

    m1_output = serialize_result(
        import_fixture_documents([FIXTURE.read_bytes()], tenant_id="tenant", repository=repository)
    )
    assert set(m1_output["imports"][0]) == {
        "import_id", "status", "replayed", "quarantine_reason"
    }

    invalid_m1 = _document()
    invalid_m1["messages"] = "invalid"
    invalid_m1_output = serialize_result(
        import_fixture_documents([_bytes(invalid_m1)], tenant_id="tenant", repository=repository)
    )
    assert set(invalid_m1_output["quarantined"][0]) == {
        "record_id", "status", "replayed"
    }


def test_m2_unknown_zone_quarantine_reason_does_not_echo_payload_value():
    sentinel = "PRIVATE_SENTINEL_ZONE"
    document = _m2_fixture_document()
    document["messages"][0]["source_time"] = "2026-06-01T12:00:00"
    document["messages"][0]["source_time_zone"] = sentinel
    payload = _bytes(document)

    accepted, quarantined = parse_documents([payload])

    assert accepted == ()
    assert len(quarantined) == 1
    assert quarantined[0].reason.startswith("messages.0.source_time_zone:")
    assert "unknown IANA time zone" in quarantined[0].reason
    assert sentinel not in quarantined[0].reason

    class RepositoryStub:
        def import_conversation(self, tenant_id, conversation):
            return ImportResult(uuid4(), "accepted", False)

        def persist_parser_quarantines(self, tenant_id, records):
            return tuple(QuarantineResult(uuid4(), "stored", False) for _ in records)

    output = serialize_result(
        import_fixture_documents([payload], tenant_id="tenant", repository=RepositoryStub())
    )
    reason = output["quarantined"][0]["validation_reason"]
    assert "messages.0.source_time_zone" in reason
    assert "unknown IANA time zone" in reason
    assert sentinel not in reason


def test_unknown_source_time_stays_unknown():
    parsed = parse_document(_bytes(_document()))
    assert parsed.messages[0].source_time_original is None
    assert parsed.messages[0].source_time_utc is None


def test_replay_keeps_identical_source_once_but_does_not_dedup_text_across_sources():
    first = _bytes(_document())
    second = _bytes(_document(source={
        "source_id": "source-2", "revision": "1", "kind": "synthetic_fixture", "locator": "other.json"
    }))
    accepted, quarantine = parse_documents([first, first, second])
    assert len(accepted) == 2
    assert quarantine == ()
    assert accepted[0].messages[0].content_parts == accepted[1].messages[0].content_parts


def test_replay_normalizes_known_source_time_deterministically():
    doc = _document()
    doc["messages"][0]["source_time"] = "2026-01-02T15:04:05"
    doc["messages"][0]["source_time_zone"] = "America/Los_Angeles"
    payload = _bytes(doc)
    first = parse_document(payload)
    replay = parse_document(payload)
    assert first.messages[0].source_time_utc == replay.messages[0].source_time_utc
    assert first.messages[0].source_time_utc == "2026-01-02T23:04:05Z"


def test_same_source_revision_with_different_bytes_is_quarantined():
    a = _document()
    b = _document()
    b["messages"][0]["content_parts"][0]["text"] = "changed"
    accepted, quarantine = parse_documents([_bytes(a), _bytes(b)])
    assert accepted == ()
    assert len(quarantine) == 2
    assert all("conflicting payloads" in item.reason for item in quarantine)


@pytest.mark.parametrize("malformed_first", [False, True])
def test_recoverable_identity_conflict_quarantines_valid_and_changed_malformed_payloads(malformed_first):
    valid = _document()
    malformed = _document()
    malformed["contract_version"] = "unsupported"
    valid_payload, malformed_payload = _bytes(valid), _bytes(malformed)
    payloads = (
        [malformed_payload, valid_payload]
        if malformed_first
        else [valid_payload, malformed_payload]
    )

    accepted, quarantined = parse_documents(payloads)

    assert accepted == ()
    assert len(quarantined) == 2
    assert all(item.source_id == "source-1" and item.source_revision == "1" for item in quarantined)
    assert all("conflicting payloads" in item.reason for item in quarantined)
    assert {item.source_sha256_utf8 for item in quarantined} == {
        sha256(valid_payload).hexdigest(), sha256(malformed_payload).hexdigest()
    }


def test_identical_malformed_replays_produce_one_quarantine_record():
    malformed = _document()
    malformed["contract_version"] = "unsupported"
    payload = _bytes(malformed)

    accepted, quarantined = parse_documents([payload, payload])

    assert accepted == ()
    assert len(quarantined) == 1
    assert quarantined[0].source_id == "source-1"
    assert quarantined[0].source_revision == "1"
    assert quarantined[0].source_sha256_utf8 == sha256(payload).hexdigest()
    assert "contract_version" in quarantined[0].reason


def test_distinct_non_byte_inputs_each_produce_a_quarantine_record():
    accepted, quarantined = parse_documents(["not bytes", {"not": "bytes"}])

    assert accepted == ()
    assert len(quarantined) == 2
    assert all(item.source_id is None and item.source_revision is None for item in quarantined)
    assert all(item.source_sha256_utf8 == "" for item in quarantined)
    assert all("payload must be bytes" in item.reason for item in quarantined)


@pytest.mark.parametrize("timestamp,reason", [
    ("2026-11-01T01:30:00", "ambiguous"),
    ("2026-03-08T02:30:00", "nonexistent"),
])
def test_dst_ambiguous_and_nonexistent_local_times_are_rejected(timestamp, reason):
    doc = _document()
    doc["messages"][0]["source_time"] = timestamp
    doc["messages"][0]["source_time_zone"] = "America/New_York"
    with pytest.raises(ContractError, match=reason):
        parse_document(_bytes(doc))


def test_explicit_offset_normalizes_to_utc_and_keeps_original_zone_provenance():
    doc = _document()
    doc["messages"][0]["source_time"] = "2026-06-01T12:00:00-04:00"
    doc["messages"][0]["source_time_zone"] = "America/New_York"
    message = parse_document(_bytes(doc)).messages[0]
    assert message.source_time_original == "2026-06-01T12:00:00-04:00"
    assert message.source_time_zone == "America/New_York"
    assert message.source_time_utc == "2026-06-01T16:00:00Z"


def test_invalid_zone_and_missing_zone_for_local_time_are_rejected():
    doc = _document()
    doc["messages"][0]["source_time"] = "2026-06-01T12:00:00"
    with pytest.raises(ContractError, match="requires its IANA"):
        parse_document(_bytes(doc))
    doc["messages"][0]["source_time_zone"] = "Mars/Olympus"
    with pytest.raises(ContractError, match="unknown IANA"):
        parse_document(_bytes(doc))


def test_malformed_utf8_json_and_duplicate_ids_are_quarantined():
    malformed = b"\xff"
    duplicate = _document()
    duplicate["messages"].append(dict(duplicate["messages"][0]))
    accepted, quarantine = parse_documents([malformed, _bytes(duplicate)])
    assert accepted == ()
    assert len(quarantine) == 2


def test_evidence_uses_unicode_code_point_offsets_exact_text_digest_and_user_role():
    text = "A🌙e\u0301Z"
    excerpt = text[1:4]
    span = EvidenceSpan("E1", "M1", "P1", 1, 4, excerpt, sha256(excerpt.encode("utf-8")).hexdigest())
    assert excerpt == "🌙e\u0301"
    assert validate_evidence_span(text, span, role="user")
    assert not validate_evidence_span(text, span, role="assistant")
    invalid = EvidenceSpan("E2", "M1", "P1", 0, 1, "wrong", "bad")
    assert not validate_evidence_span(text, invalid, role="user")


def test_parser_returns_validated_evidence_and_quarantines_invalid_or_non_user_spans():
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    document["evidence_spans"].extend([
        {
            "evidence_id": "E-invalid",
            "source_message_id": "M1",
            "content_part_id": "M1-P1",
            "start": 0,
            "end": 8,
            "text": "음악을 좋아해.",
            "sha256_utf8": "0" * 64,
        },
        {
            "evidence_id": "E-assistant",
            "source_message_id": "M5",
            "content_part_id": "M5-P1",
            "start": 0,
            "end": len("운동을 좋아하는군요."),
            "text": "운동을 좋아하는군요.",
            "sha256_utf8": sha256("운동을 좋아하는군요.".encode("utf-8")).hexdigest(),
        },
        {
            "evidence_id": "E-wrong-part",
            "source_message_id": "M1",
            "content_part_id": "M2-P1",
            "start": 0,
            "end": 8,
            "text": "음악을 좋아해.",
            "sha256_utf8": "1d28ff0ae2e57bbb181e1dd1157cf41d1c82ec17403d6a1e9bcf752d8eb46350",
        },
    ])
    result = parse_document(_bytes(document))
    assert [span.evidence_id for span in result.evidence_spans] == ["E1", "E2", "E3", "E4", "E5"]
    quarantined = {item.evidence_id: item.reason for item in result.quarantined_evidence}
    assert "digest" in quarantined["E-invalid"]
    assert "non-user" in quarantined["E-assistant"]
    assert "does not belong" in quarantined["E-wrong-part"]
