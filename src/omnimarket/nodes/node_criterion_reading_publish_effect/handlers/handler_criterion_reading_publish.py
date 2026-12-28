# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse an incomplete lab reading and date its reader from the work record's rows (OMN-28328)."""

from __future__ import annotations

from datetime import datetime

from pydantic import ValidationError

from omnimarket.models.criterion_reading import (
    ModelCriterionReading,
    ModelCriterionReadingPublishCommand,
    ModelCriterionReadingRecorded,
)


def lane_started_at(rows: tuple[str, ...], lane: str) -> datetime | None:
    """The time of the lane's first row. None when the rows hold no CLAIM of it, so its first row was not read."""
    stamps: list[datetime] = []
    claimed = False
    for row in rows:
        cells = [cell.strip() for cell in row.split("\n", 1)[0].split("|")]
        if len(cells) < 3 or not {f"lane={lane}", f"from={lane}"} & set(cells[2:]):
            continue
        try:
            stamp = datetime.fromisoformat(cells[0])
        except ValueError:
            continue
        if stamp.tzinfo is None:
            continue
        stamps.append(stamp)
        claimed = claimed or cells[1] == "CLAIM"
    return min(stamps) if claimed else None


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
