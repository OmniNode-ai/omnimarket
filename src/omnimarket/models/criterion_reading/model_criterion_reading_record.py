# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab reading recorded over the bus: the command, the record's authorship rule and the typed refusal (OMN-28329).

The command carries what the reader states as it was written, so an incomplete statement is answered with a refusal
that names the field and is not lost at the bus edge. The answer to a whole one is ``ModelCriterionReadingRecorded``.
"""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue, model_validator

from omnimarket.models.criterion_reading.model_criterion_reading import (
    ModelCriterionReading,
    ReadingShapeError,
)


class EnumReadingRefusal(StrEnum):
    """Why a reading was not recorded."""

    READING_INCOMPLETE = "reading_incomplete"
    READING_CONTRADICTS = "reading_contradicts"
    READER_IS_AUTHOR = "reader_is_author"
    READER_START_NOT_FOUND = "reader_start_not_found"
    WORK_RECORD_UNREAD = "work_record_unread"


class ModelCriterionReadingRecordCommand(BaseModel):
    """One reading to record, as its reader states it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    reading: dict[str, JsonValue]


class ModelCriterionReadingAdmission(BaseModel):
    """A whole reading beside the lanes that wrote the change: nobody records one for their own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reading: ModelCriterionReading
    author_lanes: tuple[str, ...]

    @model_validator(mode="after")
    def _reader_is_a_second_worker(self) -> ModelCriterionReadingAdmission:
        if self.reading.reader_lane in self.author_lanes:
            raise ReadingShapeError(
                "reader_lane",
                f"lane {self.reading.reader_lane} wrote this change; a second worker reads it",
            )
        return self


class ModelCriterionReadingRefused(BaseModel):
    """The typed refusal: the reason, the field it is about and the words."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    ticket_id: str
    label: str
    reason: EnumReadingRefusal
    field: str
    detail: str


__all__ = [
    "EnumReadingRefusal",
    "ModelCriterionReadingAdmission",
    "ModelCriterionReadingRecordCommand",
    "ModelCriterionReadingRefused",
]
