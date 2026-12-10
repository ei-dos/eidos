"""Request and response models for explicit date-range snapshot projection."""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from eidos.api.schemas import SnapshotSummary


class SnapshotProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    request_id: str = Field(min_length=1, max_length=256)
    item_order: int = Field(ge=0, strict=True)
    start_date: date
    end_date: date
    timezone_name: str = Field(min_length=1, max_length=128)


class SnapshotProjectResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    stored_snapshot_id: str
    replayed: bool
    summary: SnapshotSummary
