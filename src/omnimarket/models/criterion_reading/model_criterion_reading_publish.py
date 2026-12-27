# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab reading on its way in: the request, the event that carries it and the publisher's answer (OMN-28328)."""

from __future__ import annotations

from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omnimarket.models.criterion_reading.model_criterion_reading import (
    EnumReadingVerdict,
    ModelCriterionReading,
    ModelReadingExpectation,
    ModelReadingRevision,
    control_cell,
)


class ModelCriterionReadingRequest(BaseModel):
    """What the reader states. The time its job started is not here: the storing side reads it in the work record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str = Field(pattern=r"^OMN-[0-9]+$")
    label: str = Field(pattern=r"^AC[0-9]+$")
    criterion_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    verdict: EnumReadingVerdict
    revisions: tuple[ModelReadingRevision, ...] = Field(min_length=1)
    running_path: str = ""
    running_line: str = ""
    command: str = Field(min_length=1)
    expected: ModelReadingExpectation
    read_at: datetime
    reader_lane: str = Field(min_length=1)
    reader_run: str = Field(min_length=1)
    bound_check: str = ""
    # A control that failed the same expectation; a met reading without one is kept as a refusal.
    control_command: str | None = None
    control_line: str | None = None
    # Names the delivery. Left out, it is derived from the content, so the same reading sent twice keeps one key.
    correlation_id: UUID | None = None

    @field_validator("control_command", "control_line", mode="before")
    @classmethod
    def _no_control(cls, value: object) -> object:
        return control_cell(value)

    @model_validator(mode="after")
    def _named(self) -> ModelCriterionReadingRequest:
        if self.correlation_id is None:
            # A field left empty is left out, so a request without a control keeps the key it always had.
            absent = {
                n
                for n in ("control_command", "control_line")
                if getattr(self, n) is None
            }
            content = self.model_dump_json(exclude={"correlation_id"} | absent)
            object.__setattr__(self, "correlation_id", uuid5(NAMESPACE_URL, content))
        return self


class ModelCriterionReadingRecorded(BaseModel):
    """The event that carries one reading to the projection that writes it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    reading: ModelCriterionReading


class ModelCriterionReadingPublishCommand(BaseModel):
    """The request beside the work record's rows of the reader's lane, as the runtime module read them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request: ModelCriterionReadingRequest
    lane_rows: tuple[str, ...]


class ModelCriterionReadingPublishResult(BaseModel):
    """Whether the reading was published, and why not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    published: bool
    ticket_id: str
    label: str
    correlation_id: UUID
    reason: str = ""
    # "sent", or "not_sent: <why>" when the stored setting does not say to send the control fields.
    control_fields: str = ""


__all__ = [
    "ModelCriterionReadingPublishCommand",
    "ModelCriterionReadingPublishResult",
    "ModelCriterionReadingRecorded",
    "ModelCriterionReadingRequest",
]
