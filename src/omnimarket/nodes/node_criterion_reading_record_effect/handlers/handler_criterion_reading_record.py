# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the work record, let the record's own rules judge the reading and answer with one event (OMN-28329)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from importlib import resources
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.handlers.criterion_reading_work_record import (
    lane_started_at,
    writing_lanes,
)
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.criterion_reading import (
    EnumReadingRefusal,
    ModelCriterionReading,
    ModelCriterionReadingAdmission,
    ModelCriterionReadingRecordCommand,
    ModelCriterionReadingRecorded,
    ModelCriterionReadingRefused,
    ModelCriterionReadingRequest,
    ReadingShapeError,
)
from omnimarket.protocols.protocol_ledger_rows_reader import (
    LedgerReadError,
    ProtocolLedgerRowsReader,
)

NODE = "node_criterion_reading_record_effect"

Answer = ModelCriterionReadingRecorded | ModelCriterionReadingRefused


def _contract_runtime() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text)["runtime"])


def _refusal_of(error: ValidationError) -> tuple[EnumReadingRefusal, str, str]:
    """The reason, field and words of the first broken rule."""
    first = error.errors()[0]
    cause = first.get("ctx", {}).get("error")
    if isinstance(cause, ReadingShapeError):
        reason = (
            EnumReadingRefusal.READING_INCOMPLETE
            if cause.incomplete
            else EnumReadingRefusal.READING_CONTRADICTS
        )
        return reason, cause.field, str(cause)
    missing = first["type"] in ("missing", "string_too_short", "too_short")
    reason = (
        EnumReadingRefusal.READING_INCOMPLETE
        if missing
        else EnumReadingRefusal.READING_CONTRADICTS
    )
    field = ".".join(str(part) for part in first["loc"]) or "reading"
    return reason, field, first["msg"]


class HandlerCriterionReadingRecord:
    """One command in; the recorded reading or a typed refusal out. It decides nothing by itself."""

    async def handle(self, request: ModelCriterionReadingRecordCommand) -> Answer:
        stated = request.reading

        def refused(
            reason: EnumReadingRefusal, field: str, detail: str
        ) -> ModelCriterionReadingRefused:
            return ModelCriterionReadingRefused(
                correlation_id=request.correlation_id,
                ticket_id=str(stated.get("ticket_id") or ""),
                label=str(stated.get("label") or ""),
                reason=reason,
                field=field,
                detail=detail[:500],
            )

        try:
            reading_request = ModelCriterionReadingRequest.model_validate(
                {**stated, "correlation_id": str(request.correlation_id)}
            )
        except ValidationError as exc:
            return refused(*_refusal_of(exc))

        runtime = _contract_runtime()
        ledger: ProtocolLedgerRowsReader = SubprocessLedgerRowsReader(
            process_environment()
        )
        try:
            lane_rows = await asyncio.to_thread(
                ledger.rows,
                reader=runtime["ledger_reader"],
                window_hours=int(runtime["ledger_window_hours"]),
                lanes=(reading_request.reader_lane,),
            )
            ticket_rows = await asyncio.to_thread(
                ledger.rows,
                reader=runtime["ledger_reader"],
                window_hours=int(runtime["author_window_hours"]),
                ticket=reading_request.ticket_id,
            )
        except LedgerReadError as exc:
            return refused(
                EnumReadingRefusal.WORK_RECORD_UNREAD, "reader_started_at", str(exc)
            )

        started: datetime | None = lane_started_at(
            lane_rows, reading_request.reader_lane
        )
        if started is None:
            return refused(
                EnumReadingRefusal.READER_START_NOT_FOUND,
                "reader_started_at",
                f"no CLAIM of lane {reading_request.reader_lane} was read in the work record",
            )
        try:
            reading = ModelCriterionReading(
                **reading_request.model_dump(exclude={"correlation_id"}),
                reader_started_at=started,
            )
            admitted = ModelCriterionReadingAdmission(
                reading=reading,
                author_lanes=writing_lanes(ticket_rows, reading.ticket_id),
            )
        except ValidationError as exc:
            reason, field, detail = _refusal_of(exc)
            if field == "reader_lane" and not reason.value.endswith("incomplete"):
                reason = EnumReadingRefusal.READER_IS_AUTHOR
            return refused(reason, field, detail)
        return ModelCriterionReadingRecorded(
            correlation_id=request.correlation_id, reading=admitted.reading
        )


__all__ = ["HandlerCriterionReadingRecord"]
