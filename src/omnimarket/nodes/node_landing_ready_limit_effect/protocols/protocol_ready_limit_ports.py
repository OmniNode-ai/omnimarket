# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reads and writes of one ready-limit pass (OMN-27100). A read that fails raises; it never answers empty."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any, Protocol

from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyChange,
    ModelTicketParents,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    ModelPrLandingLedgerHold,
)


class ReadyLimitReadError(Exception):
    """A read the pass needs did not answer; the pass changes nothing."""


class ReadyLimitWriteError(Exception):
    """One write was refused or not answered; the next pass decides it again."""


class ProtocolReadyTickets(Protocol):
    def read(
        self, tickets: Collection[str], *, max_age_seconds: int
    ) -> ModelTicketParents:
        """The parent of each ticket; a ticket that did not answer is under ``unread``."""
        ...


class ProtocolReadyWriter(Protocol):
    """Each write is pinned to the head it was decided at."""

    def label(
        self,
        repository: str,
        number: int,
        head: str,
        *,
        add: str = "",
        remove: str = "",
    ) -> None: ...

    def draft(self, repository: str, number: int, head: str) -> None: ...

    def ready(self, repository: str, number: int, head: str) -> None: ...

    def update_base(self, repository: str, number: int, head: str) -> str:
        """Bring the base in; the head it left, which is ``head`` when the base was in already."""
        ...


class ProtocolReadyLimitPorts(Protocol):
    """Everything one pass uses, resolved from the container."""

    def now(self) -> datetime: ...

    def settings(self) -> ModelLandingPriority: ...

    def changes(
        self, repositories: Collection[str], *, now: datetime, max_age_seconds: int
    ) -> Mapping[str, tuple[ModelReadyChange, ...]]:
        """The open changes of each repository, holds not filled."""
        ...

    def holds(self, *, window_hours: int) -> tuple[ModelPrLandingLedgerHold, ...]:
        """The HOLD rows no RELEASE has ended."""
        ...

    def tickets(self, settings: ModelLandingPriority) -> ProtocolReadyTickets: ...

    def writer(self, settings: ModelLandingPriority) -> ProtocolReadyWriter: ...


#: The key the container holds the ports under.
READY_LIMIT_PORTS: type[Any] = ProtocolReadyLimitPorts

__all__ = [
    "READY_LIMIT_PORTS",
    "ProtocolReadyLimitPorts",
    "ProtocolReadyTickets",
    "ProtocolReadyWriter",
    "ReadyLimitReadError",
    "ReadyLimitWriteError",
]
