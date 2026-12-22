# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket write node bound as the ticket closer's writer (OMN-24138).

``BusTicketDoneWriter`` moves one ticket to the done state through the ticket write node: first a comment
that carries the evidence, then the transition and a fresh read, each as the same typed request ``onex ticket`` publishes. The
comment goes first, so a write that stops half way leaves the evidence and no Done. The adapter opens no bus:
the runtime binds ``call`` to the bus call ``handlers/ticket/ticket_cli.py`` makes with ``ScmBusCaller``.
"""

from __future__ import annotations

import hashlib
import json
from uuid import uuid4

from omnimarket.handlers.ticket.ticket_reply import (
    completed_result,
)
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.ticket_closer import ModelCloserWriteReceipt
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_reader import (
    BusTicketReader,
)
from omnimarket.protocols.protocol_ticket_write_call import ProtocolTicketWriteCall


def _refusal_reason(terminal: ModelScmTerminal, default: str) -> str:
    reason = terminal.payload.get("reason")
    text = reason if isinstance(reason, str) and reason else default
    cause = terminal.payload.get("terminal_failure_cause")
    if isinstance(cause, str) and cause and cause != text:
        text = f"{text}: {cause}"
    codes = terminal.payload.get("finding_codes")
    if isinstance(codes, list) and codes:
        text = f"{text} [{', '.join(str(code) for code in codes)}]"
    return text


class BusTicketDoneWriter:
    """The real backend writer: comment the evidence, then transition, through the ticket write node."""

    dispatch_calls = 3  # Evidence comment, transition, current state read.

    def __init__(self, call: ProtocolTicketWriteCall) -> None:
        self._call = call

    def _request(
        self, operation: str, ticket_id: str, lane: str, fields: dict[str, str]
    ) -> ModelTicketWriteRequest:
        identity = {"operation": operation, "ticket_id": ticket_id, **fields}
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return ModelTicketWriteRequest.model_validate(
            {
                **identity,
                "requested_by_lane": lane,
                "idempotency_key": key,
                "correlation_id": uuid4(),
            }
        )

    def _send(
        self, operation: str, ticket_id: str, lane: str, fields: dict[str, str]
    ) -> ModelCloserWriteReceipt:
        try:
            request = self._request(operation, ticket_id, lane, fields)
            terminal = self._call(request)
        except Exception as exc:
            return ModelCloserWriteReceipt(
                ok=False, reason=f"{operation} write raised {type(exc).__name__}"
            )
        if terminal.failed:
            return ModelCloserWriteReceipt(
                ok=False,
                reason=_refusal_reason(terminal, f"{operation} refused"),
            )
        result = completed_result(request, terminal)
        if result is None:
            return ModelCloserWriteReceipt(
                ok=False, reason=f"{operation} completion missing or mismatched"
            )
        return ModelCloserWriteReceipt(ok=True)

    def mark_done(
        self, ticket_id: str, *, state: str, lane: str, evidence: str
    ) -> ModelCloserWriteReceipt:
        commented = self._send(
            "comment", ticket_id, lane, {"body": f"actor: {lane} (node)\n{evidence}"}
        )
        if not commented.ok:
            return commented
        transitioned = self._send("transition", ticket_id, lane, {"state": state})
        if not transitioned.ok:
            return transitioned
        # A replayed transition can predate a reopen. Read independently with a
        # fresh key and never issue a second mutation to settle an uncertain one.
        current = BusTicketReader(self._call, lane).read(ticket_id)
        if current is None or current[0] != state:
            return ModelCloserWriteReceipt(
                ok=False, reason="transition unconfirmed by current ticket state"
            )
        return transitioned
