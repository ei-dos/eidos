import json
from hashlib import sha256
from pathlib import Path

import pytest

from eidos.ingestion import (
    ContractError,
    EvidenceSpan,
    parse_document,
    parse_documents,
    validate_evidence_span,
)


FIXTURE = Path(__file__).parents[1] / "fixtures" / "m1_synthetic.json"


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
                "content_parts": [{"type": "text", "text": "same text"}],
            }
        ],
    }


def _bytes(document):
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def test_fixture_preserves_lineage_order_unicode_and_exact_source_digest():
    raw = FIXTURE.read_bytes()
    result = parse_document(raw, import_intent="m1-acceptance")

    assert result.conversation_id == "synthetic-conversation-001"
    assert result.provenance.source_id == "synthetic:fixture-001"
    assert result.provenance.source_revision == "1"
    assert result.provenance.source_sha256_utf8 == sha256(raw).hexdigest()
    assert result.provenance.import_intent == "m1-acceptance"
    assert [message.source_message_id for message in result.messages] == [
        "synthetic-message-001", "synthetic-message-002"
    ]
    assert result.messages[0].role == "user"
    assert result.messages[0].content_parts[0]["text"] == "안녕하세요, 🌙 일정 확인 부탁해요."
    assert result.messages[0].source_time_original == "2026-01-02T15:04:05"
    assert result.messages[0].source_time_zone == "America/Los_Angeles"
    assert result.messages[0].source_time_utc == "2026-01-02T23:04:05Z"
    assert result.messages[1].source_time_utc is None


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
    span = EvidenceSpan(1, 4, excerpt, sha256(excerpt.encode("utf-8")).hexdigest())
    assert excerpt == "🌙e\u0301"
    assert validate_evidence_span(text, span, role="user")
    assert not validate_evidence_span(text, span, role="assistant")
    assert not validate_evidence_span(text, EvidenceSpan(0, 1, "wrong", "bad"), role="user")
