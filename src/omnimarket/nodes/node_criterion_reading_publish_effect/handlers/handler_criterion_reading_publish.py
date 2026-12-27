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


class CriterionReadingRefusedError(ValueError):
    """The reading is not recorded; the message is the typed reason."""


def run_started_at(rows: tuple[str, ...], lane: str, run: str) -> datetime:
    """The time of the lane's CLAIM of ``run``; a CLAIM of the lane for another run, or for none, is refused."""
    claimed: list[datetime] = []
    other_runs: set[str] = set()
    without_run = False
    for row in rows:
        cells = [cell.strip() for cell in row.split("\n", 1)[0].split("|")]
        if len(cells) < 3 or cells[1] != "CLAIM" or f"lane={lane}" not in cells[2:]:
            continue
        try:
            stamp = datetime.fromisoformat(cells[0])
        except ValueError:
            continue
        if stamp.tzinfo is None:
            continue
        # The run cell precedes the row's free text, which is the last cell.
        runs = [c.removeprefix("run=") for c in cells[2:] if c.startswith("run=")]
        if not runs:
            without_run = True
        elif runs[0] == run:
            claimed.append(stamp)
        else:
            other_runs.add(runs[0])
    if claimed:
        return min(claimed)
    if other_runs:
        raise CriterionReadingRefusedError(
            f"claim_of_another_run: lane {lane} has no CLAIM of run {run}; "
            f"it claimed {', '.join(sorted(other_runs))}"
        )
    if without_run:
        raise CriterionReadingRefusedError(
            f"claim_without_run: the CLAIM of lane {lane} names no run"
        )
    raise CriterionReadingRefusedError(
        f"reader_not_in_work_record: no CLAIM of lane {lane} was read"
    )


class HandlerCriterionReadingPublish:
    """One command in; the event to publish, or a typed refusal."""

    def handle(
        self, command: ModelCriterionReadingPublishCommand
    ) -> ModelCriterionReadingRecorded:
        request = command.request
        started = run_started_at(
            command.lane_rows, request.reader_lane, request.reader_run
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
    "run_started_at",
]
