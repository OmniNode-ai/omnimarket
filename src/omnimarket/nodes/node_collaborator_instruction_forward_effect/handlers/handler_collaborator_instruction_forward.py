# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Forward an unanswered collaborator instruction to the collaborator directly (OMN-27769).

Shape of HandlerDroppedWorkAuditScheduled: ``handle`` takes the runtime tick, gates on the overlay's interval and runs one pass.
A pass reads the ledger rows of the declared instruction type and kind inside the lookback, drops the ones older than the
window's end that were answered (a row of an answer type, from an answer lane, whose ``re`` cell names the instruction) and
the ones a sent row already names, sends each remaining instruction once through the declared channel and appends one
ledger row naming the send. The send row is the memory of the node: a second pass reads it and sends nothing. An overlay that
is missing or invalid, or a channel or ledger route that is not bound, refuses the run by name; nothing is sent on a default.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.models.model_reading import ModelLedgerEvidenceRow
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.models.model_collaborator_forward_overlay import (
    ModelCollaboratorForwardOverlay,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.models.model_collaborator_instruction import (
    ModelCollaboratorInstruction,
    ModelForwardPass,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.protocols.protocol_collaborator_channel import (
    ChannelSendError,
    ForwardPorts,
    ProtocolCollaboratorChannel,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    read_queries,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)

NODE_NAME = "node_collaborator_instruction_forward_effect"
_SEPARATOR = " | "
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_SENT_CELL = "forwarded"


def _instruction_text(row: ModelLedgerEvidenceRow) -> str:
    """The free text of a ledger row: its last pipe cell."""
    return row.raw.rsplit(_SEPARATOR, 1)[-1].strip()


def _sent_row(
    overlay: ModelCollaboratorForwardOverlay, instruction_id: str, now: datetime
) -> tuple[str, str]:
    """The ledger row naming one send, and the request id it is appended under (the same id every time for one instruction)."""
    request_id = str(
        uuid.uuid5(uuid.NAMESPACE_URL, f"onex:collaborator-forward:{instruction_id}")
    )
    row = _SEPARATOR.join(
        [
            now.strftime(_STAMP_FORMAT),
            overlay.sent_row_type,
            f"lane={overlay.sent_lane}",
            f"{_SENT_CELL}={instruction_id}",
            f"collaborator={overlay.collaborator}",
            f"channel={overlay.channel}",
            f"req={request_id}",
            f"instruction {instruction_id} sent to {overlay.collaborator} on {overlay.channel}: no operator answer in {overlay.window_seconds}s",
        ]
    )
    return row, request_id


def run_forward_pass(
    *,
    overlay: ModelCollaboratorForwardOverlay,
    source: ProtocolLedgerRowSource,
    appender: ProtocolReadingAppender,
    channel: ProtocolCollaboratorChannel,
    now: datetime,
    sent_ids: set[str],
) -> ModelForwardPass:
    """One pass: read, pick the unanswered instructions past the window, send each once, append one row per send."""
    until = now + timedelta(seconds=1)
    since = now - timedelta(seconds=overlay.lookback_seconds)
    correlation_id = uuid.uuid4().hex
    types = sorted({overlay.instruction_row_type, *overlay.answer_row_types})
    queries = [
        ModelLedgerQuery(
            since=since, until=until, row_type=row_type, correlation_id=correlation_id
        )
        for row_type in types
    ]
    queries.append(
        ModelLedgerQuery(
            since=since,
            until=until,
            row_type=overlay.sent_row_type,
            lane=overlay.sent_lane,
            correlation_id=correlation_id,
        )
    )
    answers = read_queries(source, queries)
    for answer in answers:
        if answer.error is not None:
            return ModelForwardPass(read_error=answer.error)
    rows: dict[str, ModelLedgerEvidenceRow] = {}
    for answer in answers:
        for row in answer.rows:
            rows[row.raw] = row
    answered = {
        row.cells["re"]
        for row in rows.values()
        if row.row_type in overlay.answer_row_types
        and row.cells.get("re")
        and row.cells.get("from") in overlay.answer_from
    }
    already = set(sent_ids) | {
        row.cells[_SENT_CELL]
        for row in rows.values()
        if row.row_type == overlay.sent_row_type
        and row.lane == overlay.sent_lane
        and row.cells.get(_SENT_CELL)
    }
    due = timedelta(seconds=overlay.window_seconds)
    pending = sorted(
        (
            row
            for row in rows.values()
            if row.row_type == overlay.instruction_row_type
            and row.cells.get(overlay.instruction_kind_cell) == overlay.instruction_kind
            and row.cells.get("id")
            and now - row.stamp >= due
        ),
        key=lambda row: row.stamp,
    )
    sent: list[str] = []
    send_failed: list[str] = []
    row_failed: list[str] = []
    for row in pending:
        instruction_id = row.cells["id"]
        if instruction_id in answered or instruction_id in already:
            continue
        try:
            channel.send(
                ModelCollaboratorInstruction(
                    instruction_id=instruction_id,
                    collaborator=overlay.collaborator,
                    channel=overlay.channel,
                    text=_instruction_text(row),
                )
            )
        except ChannelSendError:
            send_failed.append(instruction_id)
            continue
        sent_ids.add(instruction_id)
        sent.append(instruction_id)
        sent_row, request_id = _sent_row(overlay, instruction_id, now)
        if not appender.append(sent_row, request_id).ok:
            row_failed.append(instruction_id)
    return ModelForwardPass(
        sent=tuple(sent),
        send_failed=tuple(send_failed),
        row_failed=tuple(row_failed),
    )


class HandlerCollaboratorInstructionForward:
    """Gate on the schedule, run one pass, return the run event."""

    def __init__(
        self,
        *,
        settings: ModelCollaboratorForwardOverlay | None = None,
        ports: ForwardPorts | None = None,
        ports_error: str = "",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._gate = (
            ScheduleGate(NODE_NAME, declaration=settings)
            if settings is not None
            else None
        )
        self._ports = ports
        self._ports_error = ports_error
        self._clock = clock
        self._noted = False
        self._sent: set[str] = set()

    def _unbound_note(self) -> None:
        """Log once that the overlay is not bound: with no cadence the node cannot run, and it sends nothing."""
        if not self._noted:
            self._noted = True
            logging.getLogger(__name__).error(
                "%s: the overlay is not bound; no run will fire and nothing is sent",
                NODE_NAME,
            )

    def _event(
        self,
        request: ModelRuntimeTick,
        outcome: Literal["completed", "failed"],
        detail: str,
    ) -> ModelScheduleRunEvent:
        assert self._gate is not None
        return self._gate.run_event(
            tick_id=str(request.tick_id),
            scheduled_for=request.now,
            fired_at=self._clock(),
            outcome=outcome,
            detail=detail,
        )

    def handle(self, request: ModelRuntimeTick) -> ModelScheduleRunEvent | None:
        overlay = self._settings
        if overlay is None or self._gate is None:
            self._unbound_note()
            return None
        now = request.now.astimezone(UTC)
        if not self._gate.due(now):
            return None
        self._gate.mark(now)
        ports = self._ports
        if ports is None:
            return self._event(
                request, "failed", f"a route is not bound: {self._ports_error}"
            )
        result = run_forward_pass(
            overlay=overlay,
            source=ports.source,
            appender=ports.appender,
            channel=ports.channel,
            now=now,
            sent_ids=self._sent,
        )
        return self._event(
            request, "failed" if result.failed else "completed", result.detail
        )


__all__: list[str] = ["HandlerCollaboratorInstructionForward", "run_forward_pass"]
