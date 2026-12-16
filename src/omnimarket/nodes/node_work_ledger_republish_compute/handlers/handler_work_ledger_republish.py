# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Map accepted-row events to the old per-type row topics (OMN-19609, plan L12).

The envelope is the one the emit path builds for a live row, so a consumer of the
old topics reads a republished row exactly like a live one, and the event id is
the row's own identity: a second run of the same rows changes nothing downstream.
"""

from typing import Literal

from omnimarket.events.model_ledger_row_event import work_ledger_event_id
from omnimarket.handlers.ledger_row_parser import (
    LedgerRowRefusalError,
    parse_ledger_row,
)
from omnimarket.models.work_ledger_republish import (
    ModelWorkLedgerRepublishCommand,
    ModelWorkLedgerRepublishPlan,
    ModelWorkLedgerRepublishRefusal,
    ModelWorkLedgerRepublishRequest,
)


class HandlerWorkLedgerRepublish:
    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["COMPUTE"]:
        return "COMPUTE"

    def handle(
        self, request: ModelWorkLedgerRepublishRequest
    ) -> ModelWorkLedgerRepublishPlan:
        commands: list[ModelWorkLedgerRepublishCommand] = []
        refused: list[ModelWorkLedgerRepublishRefusal] = []
        for row in request.rows:
            try:
                event = parse_ledger_row(
                    row.raw_row, ledger_id=request.ledger_id, source=row.source
                )
            except LedgerRowRefusalError as exc:
                refused.append(
                    ModelWorkLedgerRepublishRefusal(row_id=row.row_id, reason=str(exc))
                )
                continue
            event_id = str(work_ledger_event_id(request.ledger_id, event.row_id))
            payload: dict[str, object] = {
                **event.model_dump(mode="json"),
                "event_id": event_id,
            }
            if row.ledger_seq is not None:
                payload["ledger_seq"] = row.ledger_seq
            commands.append(
                ModelWorkLedgerRepublishCommand(
                    topic=event.row_type.topic,
                    event_type=event.row_type.event_type,
                    event_id=event_id,
                    correlation_id=event.row_id,
                    payload=payload,
                )
            )
        return ModelWorkLedgerRepublishPlan(
            commands=tuple(commands), refused=tuple(refused)
        )
