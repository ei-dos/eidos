from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from eidos.hlm.embedding import EMBEDDING_VERSION
from eidos.search import LOCAL_LEXICAL_HASH_VERSION, SpanIndexMatch
from eidos.storage.repository import PostgresRepository


ROOT = Path(__file__).resolve().parents[2]


def test_search_fusion_uses_existing_model_query_vector_without_lexical_hash_gate():
    tenant_id = "synthetic-e93-tenant"
    request_id = "synthetic-e93-request"
    source_id = "chatgpt-native:synthetic-e93"
    source_revision = "synthetic-e93-revision"
    source_sha256 = "a" * 64
    import_id = uuid4()
    query_vector = (0.6, 0.8)
    start_utc = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end_utc = datetime(2026, 1, 2, tzinfo=timezone.utc)
    evidence_id = "synthetic-e93-evidence"
    exact_text = "in range semantic evidence"
    source_time = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    row = {
        "evidence_id": evidence_id,
        "source_message_id": "synthetic-e93-message",
        "content_part_id": "part:0",
        "start_offset": 0,
        "end_offset": len(exact_text),
        "text_sha256": "b" * 64,
        "exact_text": exact_text,
        "import_id": str(import_id),
        "source_id": source_id,
        "source_revision": source_revision,
    }
    hit = SpanIndexMatch(
        tenant_id=tenant_id,
        index_id=uuid4(),
        request_id=request_id,
        item_order=0,
        import_id=import_id,
        evidence_id=evidence_id,
        source_message_id=row["source_message_id"],
        content_part_id=row["content_part_id"],
        start_offset=row["start_offset"],
        end_offset=row["end_offset"],
        text_sha256=row["text_sha256"],
        source_sha256=source_sha256,
        source_locator="synthetic-e93/source.json#message",
        rights_manifest_sha256="c" * 64,
        embedding_version=EMBEDDING_VERSION,
        span_transform_version="synthetic-e93-transform-v1",
        selection_generation=1,
        distance=0.2,
    )
    repo = object.__new__(PostgresRepository)
    repo.search_music_preference_evidence = lambda *_args, **_kwargs: None
    repo.get_request_evidence = lambda *_args, **_kwargs: [row]
    repo.get_request_import = lambda *_args, **_kwargs: {
        "import": {"import_id": import_id},
        "messages": [{
            "source_message_id": row["source_message_id"],
            "source_time_state": "known",
            "source_time_utc": source_time,
        }],
    }
    queried: dict[str, object] = {}

    def search_indexed_spans(_tenant, vector, **kwargs):
        queried["vector"] = tuple(vector)
        queried.update(kwargs)
        return [hit]

    repo.search_indexed_spans = search_indexed_spans
    result = repo.search_keyword_vector_fusion(
        tenant_id,
        request_id,
        0,
        source_id=source_id,
        source_revision=source_revision,
        source_sha256=source_sha256,
        query_text="meaning-compatible query",
        query_vector=query_vector,
        embedding_version=EMBEDDING_VERSION,
        rights_manifest_bytes=b"approved synthetic rights fixture",
        start_utc=start_utc,
        end_utc=end_utc,
    )

    assert queried["vector"] == query_vector
    assert queried["embedding_version"] == EMBEDDING_VERSION
    assert queried["start_utc"] == start_utc and queried["end_utc"] == end_utc
    assert result.decision == "candidate"
    assert [match.evidence_id for match in result.matches] == [evidence_id]


def test_period_predicate_is_in_sql_before_distance_limit():
    calls: list[tuple[str, dict[str, object]]] = []

    class Result:
        def __init__(self, statement: str, params: dict[str, object]):
            self.statement = statement
            self.params = params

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
            query = str(statement)
            calls.append((query, dict(params)))
            return Result(query, params)

    class Engine:
        @contextmanager
        def begin(self):
            yield Connection()

    repo = object.__new__(PostgresRepository)
    repo._engine = Engine()
    start_utc = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end_utc = datetime(2026, 1, 2, tzinfo=timezone.utc)
    matches = repo.search_indexed_spans(
        "synthetic-e93-tenant", [1.0, 0.0],
        embedding_version=LOCAL_LEXICAL_HASH_VERSION,
        rights_manifest_bytes=(ROOT / "tests/storage/fixtures/native_span_rights_v2.json").read_bytes(),
        limit=100,
        start_utc=start_utc,
        end_utc=end_utc,
    )

    assert matches == []
    search_sql, params = calls[-1]
    predicate = search_sql.index("m.source_time_state='known'")
    distance_order = search_sql.index("ORDER BY distance")
    row_limit = search_sql.index("LIMIT :limit")
    assert predicate < distance_order < row_limit
    assert params["start_utc"] == start_utc
    assert params["end_utc"] == end_utc

