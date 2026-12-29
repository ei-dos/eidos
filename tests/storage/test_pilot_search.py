from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from eidos.hlm.embedding import EMBEDDING_VERSION
from eidos.search import SpanIndexMatch, fuse_keyword_vector_evidence
from eidos.storage.repository import PostgresRepository

ROOT = Path(__file__).resolve().parents[2]


def test_exact_non_music_query_match_is_direct_over_current_indexed_evidence():
    tenant_id = "synthetic-pilot-tenant"
    request_id = "synthetic-pilot-request"
    source_id = "chatgpt-native:synthetic-pilot-request:conversation"
    source_revision = "1"
    source_sha256 = "a" * 64
    import_id = UUID(int=1)
    exact_text = "The observatory opens at midnight."
    text_sha256 = sha256(exact_text.encode("utf-8")).hexdigest()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    row = {
        "evidence_id": "synthetic-observatory-span",
        "source_message_id": "synthetic-message",
        "content_part_id": "synthetic-part",
        "start_offset": 0,
        "end_offset": len(exact_text),
        "text_sha256": text_sha256,
        "exact_text": exact_text,
        "source_id": source_id,
        "source_revision": source_revision,
        "import_id": str(import_id),
    }
    hit = SpanIndexMatch(
        tenant_id, UUID(int=2), request_id, 0, import_id,
        row["evidence_id"], row["source_message_id"], row["content_part_id"],
        0, len(exact_text), text_sha256, source_sha256, "synthetic#/0", "b" * 64,
        EMBEDDING_VERSION, "whole-validated-span-v1", 1, 0.2,
    )

    result = fuse_keyword_vector_evidence(
        tenant_id=tenant_id,
        request_id=request_id,
        item_order=0,
        source_id=source_id,
        source_revision=source_revision,
        source_sha256=source_sha256,
        query_text="observatory midnight",
        embedding_version=EMBEDDING_VERSION,
        start_utc=start,
        end_utc=start + timedelta(days=1),
        keyword=None,
        keyword_rows=(),
        vector_hits=(hit,),
        request_evidence=(row,),
        stored_import={"messages": [{
            "source_message_id": row["source_message_id"],
            "source_time_state": "known",
            "source_time_utc": start,
        }]},
        import_id=import_id,
    )

    assert result.decision == "direct"
    assert len(result.matches) == 1
    assert result.matches[0].direct_match is True
    assert result.matches[0].slot_id is None

    music_text = "I enjoy music at midnight."
    music_row = {
        **row,
        "evidence_id": "synthetic-music-span",
        "end_offset": len(music_text),
        "exact_text": music_text,
        "text_sha256": sha256(music_text.encode("utf-8")).hexdigest(),
    }
    music_hit = replace(
        hit,
        evidence_id=music_row["evidence_id"],
        end_offset=music_row["end_offset"],
        text_sha256=music_row["text_sha256"],
    )
    music_result = fuse_keyword_vector_evidence(
        tenant_id=tenant_id,
        request_id=request_id,
        item_order=0,
        source_id=source_id,
        source_revision=source_revision,
        source_sha256=source_sha256,
        query_text="enjoy music",
        embedding_version=EMBEDDING_VERSION,
        start_utc=start,
        end_utc=start + timedelta(days=1),
        keyword=None,
        keyword_rows=(),
        vector_hits=(music_hit,),
        request_evidence=(music_row,),
        stored_import={"messages": [{
            "source_message_id": row["source_message_id"],
            "source_time_state": "known",
            "source_time_utc": start,
        }]},
        import_id=import_id,
    )
    assert music_result.decision == "direct"
    assert music_result.matches[0].direct_match is True
    assert music_result.matches[0].slot_id is None


def test_exact_lexical_lookup_is_fenced_before_limit_and_does_not_write():
    calls = []

    class Result:
        def __init__(self, statement):
            self.statement = statement

        def mappings(self):
            return self

        def one_or_none(self):
            return {"generation": 1}

        def scalar_one_or_none(self):
            return None

        def all(self):
            return []

    class Connection:
        def execute(self, statement, params):
            calls.append((str(statement), dict(params)))
            return Result(str(statement))

    class Engine:
        @contextmanager
        def begin(self):
            yield Connection()

    repo = object.__new__(PostgresRepository)
    repo._engine = Engine()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = datetime(2026, 1, 2, tzinfo=timezone.utc)
    rights_bytes = (ROOT / "tests/storage/fixtures/native_span_rights_v2.json").read_bytes()

    assert repo.search_indexed_spans(
        "synthetic-pilot-tenant",
        [1.0, 0.0],
        embedding_version=EMBEDDING_VERSION,
        rights_manifest_bytes=rights_bytes,
        request_id="synthetic-pilot-request",
        item_order=0,
        start_utc=start,
        end_utc=end,
        lexical_terms=("observatory", "midnight"),
        lexical_only=True,
        limit=100,
    ) == []

    query, params = calls[-1]
    assert "e.exact_text ~*" in query
    assert "bool_and" in query and "lexical.term" in query
    assert "x.selection_generation=:generation" in query
    assert "w.state='active'" in query
    assert "x.request_id=:request_id AND x.item_order=:item_order" in query
    assert query.index("m.source_time_state='known'") < query.index("ORDER BY distance")
    assert query.index("e.exact_text ~*") < query.index("ORDER BY distance")
    assert query.index("ORDER BY distance") < query.index("LIMIT :limit")
    assert params["lexical_terms"] == ["observatory", "midnight"]
    assert all(not any(word in statement.upper() for word in ("INSERT", "UPDATE", "DELETE"))
               for statement, _ in calls)
