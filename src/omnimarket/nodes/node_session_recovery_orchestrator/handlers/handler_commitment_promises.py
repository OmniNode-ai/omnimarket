# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a lane's open promises from the commitment rows of the ledger."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime

from omnimarket.models.commitment import (
    ModelCommitmentLedgerRequest,
    ModelCommitmentRules,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models import (
    ModelCommitmentPromisesRequest,
    ModelCommitmentPromisesResult,
    ModelPromise,
)
from omnimarket.nodes.node_session_recovery_orchestrator.protocols import (
    ProtocolCommitmentLedger,
)

_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class HandlerCommitmentPromises:
    """A lane's open commitments as promises, via the commitment ledger."""

    def __init__(
        self,
        *,
        ledger_lines: Callable[[], Sequence[str]],
        rules: ModelCommitmentRules,
        ledger: ProtocolCommitmentLedger,
    ) -> None:
        self._ledger_lines = ledger_lines
        self._rules = rules
        self._ledger = ledger

    def promises(self, lane: str, now: datetime) -> tuple[ModelPromise, ...]:
        """The ProtocolPromiseReader port the recovery renderer reads through."""
        return self.handle(ModelCommitmentPromisesRequest(lane=lane, now=now)).promises

    def handle(
        self, request: ModelCommitmentPromisesRequest
    ) -> ModelCommitmentPromisesResult:
        lane, now = request.lane, request.now
        result = self._ledger.handle(
            ModelCommitmentLedgerRequest(
                operation="successor_list",
                rules=self._rules,
                now=now,
                ledger_lines=tuple(self._ledger_lines()),
            )
        )
        promises: list[ModelPromise] = []
        for commitment in result.commitments:
            if commitment.owner != lane:
                continue
            due = (
                commitment.due.strftime(_FORMAT) if commitment.due is not None else None
            )
            if commitment.commitment_id in result.overdue:
                status = "overdue"
            elif due:
                status = "pending"
            elif commitment.requires:
                status = "conditional"
            else:
                status = "pending"
            promises.append(
                ModelPromise(
                    stamp=commitment.opened_at.strftime(_FORMAT),
                    status=status,
                    due=due,
                    condition=", ".join(commitment.requires) or None,
                    text=commitment.ask,
                )
            )
        for entry in result.malformed:
            promises.append(
                ModelPromise(
                    stamp=now.strftime(_FORMAT),
                    status="pending",
                    text=f"unreadable commitment row: {entry}",
                )
            )
        return ModelCommitmentPromisesResult(promises=tuple(promises))


__all__ = ["HandlerCommitmentPromises"]
