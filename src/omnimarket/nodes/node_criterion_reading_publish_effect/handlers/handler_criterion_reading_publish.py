# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse an incomplete lab reading and date its reader from the work record's rows (OMN-28328)."""

from __future__ import annotations

from pydantic import ValidationError

from omnimarket.handlers.criterion_reading_work_record import lane_started_at
from omnimarket.models.criterion_reading import (
    ModelCriterionReading,
    ModelCriterionReadingPublishCommand,
    ModelCriterionReadingRecorded,
)


class CriterionReadingRefusedError(ValueError):
    """The reading is not recorded; the message is the typed reason."""


class HandlerCriterionReadingPublish:
    """One command in; the event to publish, or a typed refusal."""

    def handle(
        self, command: ModelCriterionReadingPublishCommand
    ) -> ModelCriterionReadingRecorded:
        request = command.request
        started = lane_started_at(command.lane_rows, request.reader_lane)
        if started is None:
            raise CriterionReadingRefusedError(
                f"reader_not_in_work_record: no CLAIM of lane {request.reader_lane} was read"
            )
        try:
            reading = ModelCriterionReading(
                **request.model_dump(exclude={"correlation_id"}),
                reader_started_at=started,
            )
        except ValidationError as exc:
            raise CriterionReadingRefusedError(
                f"reading_incomplete: {exc.errors()[0]['msg']}"
            ) from exc
        assert request.correlation_id is not None  # the request model always names one
        return ModelCriterionReadingRecorded(
            correlation_id=request.correlation_id, reading=reading
        )


__all__ = [
    "CriterionReadingRefusedError",
    "HandlerCriterionReadingPublish",
    "lane_started_at",
]
