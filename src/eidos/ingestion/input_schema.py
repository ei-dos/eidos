"""Strict Pydantic boundary for the versioned M2 JSON input contract."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator


class _M2InputModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

class _M2SourceInput(_M2InputModel):
    source_id: StrictStr
    revision: StrictStr
    kind: Literal["synthetic_fixture", "licensed_reference", "person_provided"]
    locator: StrictStr

    @field_validator("source_id", "revision", "locator")
    @classmethod
    def non_empty_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty string")
        return value

class _M2ContentPartInput(_M2InputModel):
    model_config = ConfigDict(strict=True, extra="allow")

    content_part_id: StrictStr
    type: Literal["text"]
    text: StrictStr

    @field_validator("content_part_id")
    @classmethod
    def non_empty_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty string")
        return value

class _M2MessageInput(_M2InputModel):
    source_message_id: StrictStr
    order: StrictInt = Field(ge=0)
    role: StrictStr
    locator: StrictStr
    source_time: StrictStr | None
    source_time_zone: StrictStr | None
    content_parts: list[_M2ContentPartInput] = Field(min_length=1)

    @field_validator("source_message_id", "role", "locator")
    @classmethod
    def non_empty_message_fields(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty string")
        return value

class _M2EvidenceSpanInput(_M2InputModel):
    evidence_id: StrictStr
    source_message_id: StrictStr
    content_part_id: StrictStr
    start: StrictInt
    end: StrictInt
    text: StrictStr
    sha256_utf8: StrictStr

    @field_validator("evidence_id", "source_message_id", "content_part_id", "sha256_utf8")
    @classmethod
    def non_empty_evidence_fields(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty string")
        return value

class _M2ConversationInput(_M2InputModel):
    contract_version: Literal["m2"]
    conversation_id: StrictStr
    source: _M2SourceInput
    messages: list[_M2MessageInput]
    evidence_spans: list[_M2EvidenceSpanInput] = Field(default_factory=list)

    @field_validator("conversation_id")
    @classmethod
    def non_empty_conversation_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty string")
        return value
