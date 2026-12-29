"""Single tenant-scoped PostgreSQL repository facade.

The responsibility modules share the same instance, engine and transactions.
Existing API/CLI callers continue to use this class; there is no parallel
database or storage path.
"""
from __future__ import annotations

from sqlalchemy import Engine, create_engine

from eidos.search import KEYWORD_VECTOR_MIN_SIMILARITY as KEYWORD_VECTOR_MIN_SIMILARITY
from eidos.search import LOCAL_LEXICAL_HASH_DIMENSIONS as LOCAL_LEXICAL_HASH_DIMENSIONS
from eidos.search import LOCAL_LEXICAL_HASH_VERSION as LOCAL_LEXICAL_HASH_VERSION
from eidos.search import EvidenceSearchResult as EvidenceSearchResult
from eidos.search import FusedSpanMatch as FusedSpanMatch
from eidos.search import KeywordVectorFusionResult as KeywordVectorFusionResult
from eidos.search import SpanIndexMatch as SpanIndexMatch
from eidos.search import _local_lexical_hash_vector as _local_lexical_hash_vector
from eidos.storage.repositories.common import (
    SPAN_RIGHTS_MANIFEST_SHA256 as SPAN_RIGHTS_MANIFEST_SHA256,
)
from eidos.storage.repositories.common import (
    SPAN_TO_INDEX_TRANSFORM_VERSION as SPAN_TO_INDEX_TRANSFORM_VERSION,
)
from eidos.storage.repositories.common import (
    SPAN_UNICODE_RIGHTS_MANIFEST_SHA256 as SPAN_UNICODE_RIGHTS_MANIFEST_SHA256,
)
from eidos.storage.repositories.common import (
    ActiveImportSelection as ActiveImportSelection,
)
from eidos.storage.repositories.common import ImportJobBusyError as ImportJobBusyError
from eidos.storage.repositories.common import ImportJobClaim as ImportJobClaim
from eidos.storage.repositories.common import ImportResult as ImportResult
from eidos.storage.repositories.common import NativeRequestItem as NativeRequestItem
from eidos.storage.repositories.common import (
    PdmPersistenceResult as PdmPersistenceResult,
)
from eidos.storage.repositories.common import QuarantineResult as QuarantineResult
from eidos.storage.repositories.common import RequestItemStatus as RequestItemStatus
from eidos.storage.repositories.common import RequestResult as RequestResult
from eidos.storage.repositories.common import (
    SnapshotPersistenceResult as SnapshotPersistenceResult,
)
from eidos.storage.repositories.common import SpanIndexWrite as SpanIndexWrite
from eidos.storage.repositories.common import (
    SpanRightsWithdrawal as SpanRightsWithdrawal,
)
from eidos.storage.repositories.deletion import DeletionRepository
from eidos.storage.pilot_deletion import PilotDeletionRepository
from eidos.storage.repositories.index import EvidenceIndexRepository
from eidos.storage.repositories.ingestion import ImportRepository
from eidos.storage.repositories.projection import ProjectionRepository
from eidos.storage.repositories.selection import SelectionRepository


class PostgresRepository(
    EvidenceIndexRepository,
    SelectionRepository,
    ImportRepository,
    PilotDeletionRepository,
    DeletionRepository,
    ProjectionRepository,
):
    """Persist and retrieve data under an authenticated tenant."""

    def __init__(self, engine: Engine | str) -> None:
        self._engine = create_engine(engine, pool_pre_ping=True) if isinstance(engine, str) else engine
