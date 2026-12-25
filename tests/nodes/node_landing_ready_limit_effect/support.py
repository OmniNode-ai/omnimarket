# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings and changes the ready-limit tests share (OMN-27100)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyChange,
    ModelTicketParents,
)
from omnimarket.nodes.node_landing_ready_limit_effect.protocols.protocol_ready_limit_ports import (
    ProtocolReadyTickets,
    ProtocolReadyWriter,
    ReadyLimitReadError,
    ReadyLimitWriteError,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    ModelPrLandingLedgerHold,
)

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
LABEL = "waits-for-room"
REPO = "synthetic-repo"
#: OMN-1 is the first class's root, OMN-2 the second's; OMN-11 and OMN-12 sit under them, OMN-13 under neither.
TICKETS = ModelTicketParents(
    parents={"OMN-11": "OMN-1", "OMN-12": "OMN-2", "OMN-13": None}
)
FIRST, SECOND, REST = "OMN-11", "OMN-12", "OMN-13"


def document(ready: int = 2, **changes: Any) -> dict[str, Any]:
    return {
        "act": True,
        "authors": ["operator", "writer-app"],
        "classes": [
            {"name": "unblocks", "tickets": ["OMN-1"], "opens_ready": True},
            {"name": "runtime", "tickets": ["OMN-2"], "opens_ready": True},
            {"name": "rest", "tickets": [], "opens_ready": False},
        ],
        "repositories": {
            REPO: {"ready": ready, "drafts_per_pass": 10, "returns_per_pass": 2}
        },
        "label": LABEL,
        "near_end_pending": 2,
        "state_max_age_seconds": 600,
        "ticket_max_age_seconds": 3600,
        "ticket_max_depth": 8,
        "hold_window_hours": 720,
        "bus_lane": "dev",
        "bus_timeout_seconds": 30,
        **changes,
    }


def settings(ready: int = 2, **changes: Any) -> ModelLandingPriority:
    return ModelLandingPriority.model_validate(document(ready, **changes))


def change(number: int, ticket: str = REST, **fields: Any) -> ModelReadyChange:
    """One ready change with a red check; a lower number is older."""
    return ModelReadyChange.model_validate(
        {
            "number": number,
            "head_sha": f"{number:040x}",
            "title": f"fix({ticket}): synthetic change",
            "author": "operator",
            "draft": False,
            "created_at": NOW - timedelta(days=30) + timedelta(hours=number),
            "red_checks": 1,
            "total_checks": 9,
            **fields,
        }
    )


def waiting(number: int, ticket: str = REST, **fields: Any) -> ModelReadyChange:
    return change(number, ticket, draft=True, labels=(LABEL,), **fields)


MOVED = "f" * 40


class Ports:
    """Every port in one: `fails` names the read or write that raises."""

    def __init__(
        self,
        changes: list[ModelReadyChange],
        *,
        config: ModelLandingPriority | None = None,
        holds: tuple[ModelPrLandingLedgerHold, ...] = (),
        fails: str = "",
    ) -> None:
        self.open, self.config = changes, config or settings()
        self.held, self.fails = holds, fails
        self.writes: list[tuple[object, ...]] = []
        self.asked: list[list[str]] = []

    def now(self) -> datetime:
        return NOW

    def settings(self) -> ModelLandingPriority:
        self.answers("settings")
        return self.config

    def changes(
        self, repositories: Collection[str], *, now: datetime, max_age_seconds: int
    ) -> Mapping[str, tuple[ModelReadyChange, ...]]:
        self.answers("changes")
        return {r: tuple(self.open) for r in repositories}

    def holds(self, *, window_hours: int) -> tuple[ModelPrLandingLedgerHold, ...]:
        self.answers("holds")
        return self.held

    def tickets(self, settings: ModelLandingPriority) -> ProtocolReadyTickets:
        return self

    def writer(self, settings: ModelLandingPriority) -> ProtocolReadyWriter:
        return self

    def read(
        self, tickets: Collection[str], *, max_age_seconds: int
    ) -> ModelTicketParents:
        self.answers("tickets")
        self.asked.append(list(tickets))
        return ModelTicketParents(
            parents={t: TICKETS.parents[t] for t in tickets if t in TICKETS.parents}
        )

    def answers(self, name: str) -> None:
        if self.fails == name:
            raise ReadyLimitReadError(f"{name}: no answer")

    def wrote(self, *call: object) -> None:
        self.writes.append(call)
        if self.fails == call[0]:
            raise ReadyLimitWriteError(f"{call[0]}: refused")

    def label(
        self,
        repository: str,
        number: int,
        head: str,
        *,
        add: str = "",
        remove: str = "",
    ) -> None:
        self.wrote("label" if add else "unlabel", number, head, add or remove)

    def draft(self, repository: str, number: int, head: str) -> None:
        self.wrote("draft", number, head)

    def ready(self, repository: str, number: int, head: str) -> None:
        self.wrote("ready", number, head)

    def update_base(self, repository: str, number: int, head: str) -> str:
        self.wrote("update_base", number, head)
        return MOVED
