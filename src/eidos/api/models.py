"""Request and response models for explicit date-range snapshot projection."""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from eidos.api.schemas import SnapshotSummary


class SnapshotProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    conversation_choice: int = Field(ge=1, strict=True)
    selection_generation: int = Field(ge=1, strict=True)
    start_date: date
    end_date: date
    timezone_name: str = Field(min_length=1, max_length=128)


class SnapshotProjectResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    stored_snapshot_id: str
    replayed: bool
    summary: SnapshotSummary
