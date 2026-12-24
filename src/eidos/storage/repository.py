"""Single tenant-scoped PostgreSQL repository facade.

The responsibility modules share the same instance, engine and transactions.
Existing API/CLI callers continue to use this class; there is no parallel
database or storage path.
"""
from __future__ import annotations

from sqlalchemy import Engine, create_engine

from eidos.storage._repository_common import (
    ActiveImportSelection,
    ImportJobBusyError,
    ImportJobClaim,
    ImportResult,
    NativeRequestItem,
    PdmPersistenceResult,
    QuarantineResult,
    RequestItemStatus,
    RequestResult,
    SPAN_RIGHTS_MANIFEST_SHA256,
    SPAN_TO_INDEX_TRANSFORM_VERSION,
    SPAN_UNICODE_RIGHTS_MANIFEST_SHA256,
    SnapshotPersistenceResult,
    SpanIndexWrite,
    SpanRightsWithdrawal,
    _RequestItem,
    _SNAPSHOT_PROJECTION_GEOMETRY,
    _SPAN_RIGHTS_ALLOWED_PATHS,
    _SPAN_RIGHTS_OPERATIONS,
    _SPAN_SOURCE_RIGHTS_MANIFEST_BY_SHA256,
    _SPAN_UNICODE_RIGHTS_ALLOWED_PATHS,
    _canonical_json,
    _canonical_sha256,
    _eligible_selection_evidence,
    _get_import,
    _identified_evidence_search_result,
    _lock_active_snapshot_aliases,
    _lock_identities,
    _lock_identity,
    _lock_snapshot_request_aliases,
    _native_conversation_sha256,
    _parse_utc,
    _pdm_observation_matches,
    _prepare_items,
    _prepare_native_request_items,
    _request_fingerprint,
    _required_request_id,
    _required_tenant,
    _set_tenant,
    _snapshot_content,
    _snapshot_native_rights_are_current,
    _snapshot_selection_is_current,
    _snapshot_sha256,
    _snapshot_slots,
    _source_time_metadata,
    _valid_digest,
    _valid_index_evidence,
    _validate_native_span_rights,
    _validated_span_vector,
)
from eidos.search import (
    EvidenceSearchResult,
    FusedSpanMatch,
    KeywordVectorFusionResult,
    SpanIndexMatch,
    KEYWORD_VECTOR_MIN_SIMILARITY,
    LOCAL_LEXICAL_HASH_DIMENSIONS,
    LOCAL_LEXICAL_HASH_VERSION,
    _local_lexical_hash_vector,
)
from eidos.storage.repository_index import EvidenceIndexRepository
from eidos.storage.repository_selection import SelectionRepository
from eidos.storage.repository_import import ImportRepository
from eidos.storage.repository_deletion import DeletionRepository
from eidos.storage.repository_projection import ProjectionRepository


class PostgresRepository(
    EvidenceIndexRepository,
    SelectionRepository,
    ImportRepository,
    DeletionRepository,
    ProjectionRepository,
):
    """Persist and retrieve data under an authenticated tenant."""

    def __init__(self, engine: Engine | str) -> None:
        self._engine = create_engine(engine, pool_pre_ping=True) if isinstance(engine, str) else engine
