"""Request and response models for explicit date-range snapshot projection."""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field, model_validator

from eidos.api.schemas import SnapshotSummary


class SnapshotProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    request_id: str | None = Field(default=None, min_length=1, max_length=256)
    item_order: int | None = Field(default=None, ge=0, strict=True)
    conversation_choice: int | None = Field(default=None, ge=1, strict=True)
    selection_generation: int | None = Field(default=None, ge=1, strict=True)
    start_date: date
    end_date: date
    timezone_name: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def require_one_selection_mode(self) -> "SnapshotProjectRequest":
        stored = self.request_id is not None and self.item_order is not None
        visible = self.conversation_choice is not None and self.selection_generation is not None
        if stored == visible:
            raise ValueError("provide exactly one complete selection mode")
        if (self.request_id is None) != (self.item_order is None):
            raise ValueError("stored selection fields must be provided together")
        if (self.conversation_choice is None) != (self.selection_generation is None):
            raise ValueError("visible selection fields must be provided together")
        return self


class SnapshotProjectResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    stored_snapshot_id: str
    replayed: bool
    summary: SnapshotSummary
