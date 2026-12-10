"""Typed response contracts for read-only snapshot and evidence endpoints."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class CellSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    slot_id: str
    coordinates: tuple[float, float, float]
    frequency: float
    brightness: float
    observation_count: int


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
    source_time_state: Literal["known", "unknown"]
    source_time_utc: datetime | None


class EvidenceSearchResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    decision: Literal["supported", "abstain"]
    claim: str | None
    evidence: tuple[EvidenceSearchSpanResponse, ...]
    unknown_time_evidence: tuple[EvidenceSearchSpanResponse, ...]
    reason: Literal["insufficient", "unknown_time_only", "ambiguous", "unsupported"] | None
