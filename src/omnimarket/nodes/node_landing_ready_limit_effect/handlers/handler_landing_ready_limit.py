# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass of the ready limit: read, decide per repository, then move the changes (OMN-27100).

The settings record, the PR watcher's state, the ledger's holds and the tickets' parents are read first. One that fails
ends the pass with nothing changed and the failure named. Writes are made only when the settings store's own record says
``act``: a request that carries settings, or asks for a shadow pass, decides and reports.

A draft is made label first, so a draft without the label is never this node's. A change comes back base first, while it
is still a draft, so its full run starts once, at the head that has the base in it.
"""

from __future__ import annotations

from omnibase_core.container import ModelONEXContainer

from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.nodes.node_landing_ready_limit_effect.handlers.decide_ready_limit import (
    decide_ready_limit,
    ticket_of,
)
from omnimarket.nodes.node_landing_ready_limit_effect.handlers.ticket_parents import (
    read_ticket_parents,
)
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyChange,
    ModelReadyLimitRequest,
    ModelReadyLimitResult,
    ModelReadyPlan,
    ModelReadyRow,
    ModelReadyWrite,
)
from omnimarket.nodes.node_landing_ready_limit_effect.protocols.protocol_ready_limit_ports import (
    READY_LIMIT_PORTS,
    ProtocolReadyLimitPorts,
    ProtocolReadyWriter,
    ReadyLimitReadError,
    ReadyLimitWriteError,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.gate_facts import (
    holds_in_force,
)


class HandlerLandingReadyLimit:
    """Keeps the declared number of our changes ready in each repository, highest class first."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._ports: ProtocolReadyLimitPorts = container.get_service(READY_LIMIT_PORTS)

    def handle(self, request: ModelReadyLimitRequest) -> ModelReadyLimitResult:
        try:
            settings = request.settings or self._ports.settings()
            plans = self._plans(settings)
        except ReadyLimitReadError as exc:
            return ModelReadyLimitResult(
                correlation_id=request.correlation_id, unread=str(exc)
            )
        if not settings.act or request.shadow or request.settings is not None:
            return ModelReadyLimitResult(
                correlation_id=request.correlation_id, plans=plans
            )
        writer = self._ports.writer(settings)
        return ModelReadyLimitResult(
            correlation_id=request.correlation_id,
            acted=True,
            plans=plans,
            writes=tuple(
                write
                for plan in plans
                for write in self._writes(writer, settings.label, plan)
            ),
        )

    def _writes(
        self, writer: ProtocolReadyWriter, label: str, plan: ModelReadyPlan
    ) -> list[ModelReadyWrite]:
        """The plan's writes; nothing comes back after a draft that failed, so the limit is never passed."""
        rows = (*plan.moved("unlabel"), *plan.moved("draft"))
        writes = [self._write(writer, label, plan.repository, row) for row in rows]
        if all(write.done for write in writes if write.move == "draft"):
            writes += [
                self._write(writer, label, plan.repository, row)
                for row in plan.moved("return")
            ]
        return writes

    def _plans(self, settings: ModelLandingPriority) -> tuple[ModelReadyPlan, ...]:
        now = self._ports.now()
        read = self._ports.changes(
            settings.repositories,
            now=now,
            max_age_seconds=settings.state_max_age_seconds,
        )
        holds = self._ports.holds(window_hours=settings.hold_window_hours)
        ours: dict[str, list[ModelReadyChange]] = {
            repository: [
                change.model_copy(
                    update={
                        "holds": holds_in_force(
                            holds,
                            repository=repository,
                            pr_number=change.number,
                            now=now,
                        )
                    }
                )
                for change in read[repository]
                if change.author in settings.authors
                and (not change.draft or settings.label in change.labels)
            ]
            for repository in settings.repositories
        }
        tickets = read_ticket_parents(
            {ticket_of(c) for changes in ours.values() for c in changes},
            settings,
            self._ports.tickets(settings),
        )
        return tuple(
            decide_ready_limit(repository, changes, tickets, settings)
            for repository, changes in ours.items()
        )

    @staticmethod
    def _write(
        writer: ProtocolReadyWriter, label: str, repository: str, row: ModelReadyRow
    ) -> ModelReadyWrite:
        head = row.head_sha
        try:
            if row.move == "draft":
                writer.label(repository, row.number, head, add=label)
                writer.draft(repository, row.number, head)
            else:
                if row.move == "return":
                    head = writer.update_base(repository, row.number, head)
                    writer.ready(repository, row.number, head)
                writer.label(repository, row.number, head, remove=label)
        except ReadyLimitWriteError as exc:
            return ModelReadyWrite(
                repository=repository,
                number=row.number,
                move=row.move,
                done=False,
                detail=str(exc),
            )
        return ModelReadyWrite(
            repository=repository, number=row.number, move=row.move, done=True
        )


__all__ = ["HandlerLandingReadyLimit"]
