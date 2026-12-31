"""Typed response contracts for read-only snapshot and evidence endpoints."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field
from eidos.moonphase.display import display_brightness


class CellSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    slot_id: str
    coordinates: tuple[float, float, float]
    frequency: float
    brightness: float
    observation_count: int

    @computed_field
    @property
    def display_brightness(self) -> int:
        return display_brightness(self.brightness)


class SnapshotSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    stored_snapshot_id: str
    snapshot_id: str
    status: Literal["ready", "empty"]
    selection_version: str
    map_version: str
    crosswalk_version: str
    formula_version: str
    geometry_version: str
    observation_rule_versions: tuple[str, ...]
    start_utc: datetime
    end_utc: datetime
    timezone_name: str
    active_cell_count: int
    unknown_time_observation_count: int
    unassigned_count: int
    cell_states: tuple[CellSummary, ...]


class VisibleMoonphaseSnapshotResponse(BaseModel):
    """Current 2D state without internal request or stored-snapshot identities."""

    model_config = ConfigDict(frozen=True)

    selection_generation: int
    status: Literal["ready", "empty"]
    selection_version: str
    map_version: str
    crosswalk_version: str
    formula_version: str
    geometry_version: str
    observation_rule_versions: tuple[str, ...]
    start_utc: datetime
    end_utc: datetime
    timezone_name: str
    active_cell_count: int
    unknown_time_observation_count: int
    unassigned_count: int
    cell_states: tuple[CellSummary, ...]
    profiles: tuple["VisibleEgoProfile", ...]


class VisibleEgoProfile(BaseModel):
    """One approved animal perspective with its current aggregate cells."""

    model_config = ConfigDict(frozen=True)

    axis_id: str
    name: str
    animal: str
    perspective: str
    tone: str
    expansion_topic: str
    active: bool
    status: Literal["observed", "unobserved"]
    active_cell_count: int
    observation_count: int
    cell_states: tuple[CellSummary, ...]


class VisibleMoonphaseGeometrySlot(BaseModel):
    model_config = ConfigDict(frozen=True)

    slot_id: str
    axis_id: str
    region_number: int
    slot_number: int
    coordinates: tuple[float, float, float]


class VisibleMoonphaseGeometryResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["approved"]
    map_version: str
    geometry_version: str
    table_sha256: str
    slots: tuple[VisibleMoonphaseGeometrySlot, ...]


class DirectionalGeometrySpokeIndex(BaseModel):
    model_config = ConfigDict(frozen=True)

    axis_id: str
    first_index: int
    last_index: int


class DirectionalGeometryMeaningIndex(BaseModel):
    model_config = ConfigDict(frozen=True)

    meaning_id: str
    center_index: int
    spoke_axes: tuple[DirectionalGeometrySpokeIndex, ...]


class DirectionalGeometryIndexManifest(BaseModel):
    model_config = ConfigDict(frozen=True)

    address_version: str
    layout_version: str
    position_count: int
    meanings: tuple[DirectionalGeometryMeaningIndex, ...]


class VisibleDirectionalGeometryResponse(BaseModel):
    """One immutable, authenticated transfer of the approved renderer position pack."""

    model_config = ConfigDict(frozen=True)

    status: Literal["approved"]
    geometry_version: str
    map_version: str
    table_sha256: str
    address_version: str
    layout_version: str
    coordinate_format: Literal["interleaved-f32le-xyz"]
    position_count: int
    positions_sha256: str
    positions_f32le_base64: str
    index_manifest: DirectionalGeometryIndexManifest


class CurrentDirectionalLightResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    address_id: str
    display_brightness: int = Field(ge=1, le=99)


class CurrentDirectionalSparseResponse(BaseModel):
    """Current selected directional result without source or storage identities."""

    model_config = ConfigDict(frozen=True)

    status: Literal["ready", "empty"]
    selection_generation: int
    start_utc: datetime
    end_utc: datetime
    map_version: str
    model_revision: str
    embedding_version: str
    address_version: str
    layout_version: str
    formula_version: str
    lights: tuple[CurrentDirectionalLightResponse, ...]


class PilotLoginRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    user_id: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=12, max_length=1024)


class PilotUserIssueRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    user_id: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=12, max_length=1024)


class PilotUserIssueResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: str


class PilotAdminJobCreateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_user_id: str = Field(min_length=1, max_length=200)
    idempotency_key: str = Field(min_length=1, max_length=200)
    filename: str = Field(min_length=1, max_length=512)
    content_base64: str = Field(min_length=4, max_length=16_000)


class PilotAdminJobFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    filename: str = Field(min_length=1, max_length=512)
    content_base64: str = Field(min_length=4, max_length=16_000)


class PilotAdminJobBatchCreateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_user_id: str = Field(min_length=1, max_length=200)
    idempotency_key: str = Field(min_length=1, max_length=200)
    files: tuple[PilotAdminJobFile, PilotAdminJobFile]


class PilotAdminJobResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    job_id: UUID
    target_user_id: str
    state: Literal["pending", "running", "failed", "completed", "cancelled", "deleted"]
    attempt: int
    failure_code: str | None
    phase: str | None
    items_total: int | None
    items_completed: int | None
    result_status: Literal[
        "received", "completed", "completed_with_errors", "quarantined",
        "cancelled", "deleted", "source_deleted",
    ] | None
    accepted_items: int | None
    quarantined_items: int | None


class PilotAdminJobListResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    jobs: tuple[PilotAdminJobResponse, ...]


class PilotPartialMoonphaseResponse(BaseModel):
    """Read-only committed projection preview, never a stored final snapshot."""

    model_config = ConfigDict(frozen=True)

    status: Literal["partial", "unavailable"]
    selection_generation: int
    projected_items: int
    accepted_items: int
    active_cell_count: int
    start_utc: datetime | None
    end_utc: datetime | None
    geometry_version: str | None
    cell_states: tuple[CellSummary, ...]


class PilotAdminJobRecoveryResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    scheduled_jobs: int


class VisibleMoonphaseEvidenceSpan(BaseModel):
    model_config = ConfigDict(frozen=True)

    source_role: Literal["user"]
    start_offset: int
    end_offset: int
    text_sha256: str
    exact_text: str


class VisibleMoonphaseCellEvidenceResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["observed", "unobserved"]
    reason: str | None
    evidence: tuple[VisibleMoonphaseEvidenceSpan, ...]


class AnimalDetailPeriod(BaseModel):
    model_config = ConfigDict(frozen=True)

    start_utc: datetime
    end_utc: datetime


class AnimalDetailEvidenceRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    evidence_id: str
    source_role: Literal["user"]


class AnimalDetailClaim(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    evidence: tuple[AnimalDetailEvidenceRef, ...]


class AnimalObservationDetailResponse(BaseModel):
    """Optional local detail tied to current permitted evidence and period."""

    model_config = ConfigDict(frozen=True)

    status: Literal["generated", "unavailable", "insufficient_evidence", "fallback"]
    axis_id: str
    animal: str
    summary: str
    claims: tuple[AnimalDetailClaim, ...]
    period: AnimalDetailPeriod
    uncertainty: Literal["bounded_period", "includes_unknown_time"]
    evidence: tuple[AnimalDetailEvidenceRef, ...]


class RequestItemStatusResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    request_id: str
    item_order: int
    request_phase: Literal[
        "received", "completed", "completed_with_errors", "quarantined", "cancelled"
    ]
    job_phase: Literal[
        "not_started", "not_recorded", "claimed", "retryable",
        "completed", "completed_with_errors", "quarantined", "cancelled",
    ]
    item_outcome: Literal["pending", "accepted", "duplicate", "quarantined", "cancelled"]
    reason_code: Literal["parser_quarantine", "identity_conflict"] | None
    selected: bool
    selection_generation: int | None
    import_id: str | None
    contract_version: str | None
    parser_version: str | None


class NativeImportFileRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    filename: str = Field(min_length=1, max_length=512)
    content_base64: str = Field(min_length=4, max_length=32_000_000)


class NativeImportRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: str = Field(min_length=1, max_length=256)
    export_namespace: str = Field(min_length=1, max_length=256)
    import_intent: str = Field(min_length=1, max_length=128)
    files: tuple[NativeImportFileRequest, ...] = Field(min_length=1, max_length=32)


class NativeImportOutcomeResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    item_order: int
    conversation_id: str | None
    source_id: str | None
    source_revision: str | None
    source_sha256: str
    source_locator: str
    disposition: Literal["accepted", "duplicate", "abstained"]
    item_outcome: Literal["pending", "accepted", "duplicate", "quarantined", "cancelled"]
    reason_code: str | None


class NativeImportResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    request_id: str
    request_status: str
    replayed: bool
    fingerprint: str
    outcomes: tuple[NativeImportOutcomeResponse, ...]


class EvidenceSpanResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    observation_id: str
    evidence_id: str
    source_message_id: str
    source_role: Literal["user"]
    content_part_id: str
    start_offset: int
    end_offset: int
    text_sha256: str
    exact_text: str


class CellEvidenceResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["observed", "unobserved"]
    evidence: tuple[EvidenceSpanResponse, ...]


class EvidenceSearchSpanResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    evidence_id: str
    observation_id: str
    source_id: str
    source_revision: str
    source_message_id: str
    source_role: Literal["user"]
    content_part_id: str
    start_offset: int
    end_offset: int
    text_sha256: str
    exact_text: str
    span_transform_version: str | None = None
    import_id: str | None = None
    request_id: str | None = None
    item_order: int | None = None
    source_time_state: Literal["known", "unknown"]
    source_time_utc: datetime | None


class EvidenceSearchResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    result_id: str | None
    decision: Literal["supported", "abstain"]
    claim: str | None
    evidence: tuple[EvidenceSearchSpanResponse, ...]
    unknown_time_evidence: tuple[EvidenceSearchSpanResponse, ...]
    reason: Literal["insufficient", "unknown_time_only", "ambiguous", "unsupported"] | None


class VisibleFusionMatchResponse(BaseModel):
    """Safe display fields for one currently permitted evidence hit."""

    model_config = ConfigDict(frozen=True)

    match_number: int = Field(ge=1)
    slot_id: str | None
    exact_text: str
    source_role: Literal["user"]
    start_offset: int
    end_offset: int
    direct_match: bool
    similarity: float
    brightness: int = Field(ge=0, le=99)
    reason: Literal["approved_synthetic_evidence", "owner_local_evidence"]


class VisibleFusionSearchResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    decision: Literal["direct", "candidate", "abstain"]
    source: Literal["approved_synthetic", "owner_local_pilot"]
    reason: str | None
    matches: tuple[VisibleFusionMatchResponse, ...]


class VisibleFusionSearchRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    conversation_choice: int | None = Field(default=None, ge=1)
    selection_generation: int = Field(ge=1)
    query_text: str = Field(min_length=1, max_length=512)
    start_utc: datetime | None = None
    end_utc: datetime | None = None


class EvidenceTimeOption(BaseModel):
    model_config = ConfigDict(frozen=True)

    label: str
    start_utc: datetime | None
    end_utc: datetime | None


class VisibleEvidenceConversation(BaseModel):
    model_config = ConfigDict(frozen=True)

    choice: int
    label: str
    time_options: tuple[EvidenceTimeOption, ...]


class EvidenceOptionsResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    selection_generation: int
    conversations: tuple[VisibleEvidenceConversation, ...]


class SnapshotLineageRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    request_id: str
    item_order: int
    status: Literal["completed", "completed_with_errors"]


class SnapshotLineageAlias(BaseModel):
    model_config = ConfigDict(frozen=True)

    request_id: str
    item_order: int
    import_id: str


class SnapshotLineageImport(BaseModel):
    model_config = ConfigDict(frozen=True)

    import_id: str
    status: Literal["accepted"]
    intent: str
    source_kind: str
    source_id: str
    source_revision: str
    source_sha256: str
    contract_version: str
    parser_version: str


class SnapshotLineageMessage(BaseModel):
    model_config = ConfigDict(frozen=True)

    source_message_id: str
    message_order: int
    role: Literal["user"]
    locator: str
    source_time_state: Literal["known", "unknown"]
    source_time_original: str | None
    source_time_zone: str | None
    source_time_utc: datetime | None


class SnapshotLineageEvidence(BaseModel):
    model_config = ConfigDict(frozen=True)

    evidence_id: str
    content_part_id: str
    start_offset: int
    end_offset: int
    text_sha256: str


class SnapshotLineageHlm(BaseModel):
    model_config = ConfigDict(frozen=True)

    resolution_id: str | None
    catalog_version: str | None
    resolver_version: str | None
    decision: Literal["mapped", "broader", "abstain"] | None
    concept_id: str | None
    candidate_ids: tuple[str, ...] | None
    reason_code: str | None


class SnapshotLineagePdm(BaseModel):
    model_config = ConfigDict(frozen=True)

    observation_id: str
    observation_version: str
    observation_type: str
    observation_source_id: str
    observation_source_revision: str
    observation_message_id: str
    observation_message_locator: str
    observation_role: Literal["user"]
    observation_part_id: str
    observation_start_offset: int
    observation_end_offset: int
    observation_text_sha256: str
    observation_time_state: Literal["known", "unknown"]
    observation_time_original: str | None
    observation_time_zone: str | None
    observation_time_utc: datetime | None
    map_version: str
    crosswalk_version: str
    membership_reason: str
    membership_weight: float
    cosine_similarity: float | None = None
    model_revision: str | None = None
    embedding_version: str | None = None
    rule_sha256: str | None = None


class SnapshotLineageSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    stored_snapshot_id: str
    snapshot_id: str
    active_selection_generation: int
    active_aliases: tuple[SnapshotLineageAlias, ...]
    selection_version: str
    observation_rule_versions: tuple[str, ...]
    map_version: str
    crosswalk_version: str
    formula_version: str
    geometry_version: str


class SnapshotCellLineageResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    request: SnapshotLineageRequest
    imported: SnapshotLineageImport
    message: SnapshotLineageMessage
    evidence: SnapshotLineageEvidence
    hlm: SnapshotLineageHlm
    pdm: SnapshotLineagePdm
    snapshot: SnapshotLineageSnapshot


class JourneyCellValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slot_id: str
    brightness: float


class JourneyFrameResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_time_utc: datetime
    active_cell_count: int
    cells: tuple[JourneyCellValue, ...]


class MoonphaseJourneyResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["ready", "no_data"]
    selection_generation: int
    start_utc: datetime
    end_utc: datetime
    unknown_time_observation_count: int
    frames: tuple[JourneyFrameResponse, ...]
    expression: "ExpressionJourneyResponse | None" = None


class ExpressionCellResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    meaning_id: str
    active_count: int
    brightness: int
    evidence_count: int


class ExpressionJourneyFrameResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_time_utc: datetime | None
    current: tuple[ExpressionCellResponse, ...]
    final: bool


class ExpressionJourneyResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    layout_version: str
    frames: tuple[ExpressionJourneyFrameResponse, ...]
    unknown_time_evidence_count: int


class VisibleExpressionCurrentResponse(VisibleMoonphaseSnapshotResponse):
    expression: "ExpressionCurrentResponse | None" = None


class ExpressionCurrentResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    layout_version: str
    current: tuple[ExpressionCellResponse, ...]
    unknown_time_evidence_count: int
