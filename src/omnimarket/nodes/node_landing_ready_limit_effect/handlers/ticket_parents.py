# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The parents the class walk needs, read through the ticket port (OMN-27100)."""

from __future__ import annotations

from collections.abc import Iterable

from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelTicketParents,
)
from omnimarket.nodes.node_landing_ready_limit_effect.protocols.protocol_ready_limit_ports import (
    ProtocolReadyTickets,
)


def read_ticket_parents(
    tickets: Iterable[str],
    settings: ModelLandingPriority,
    source: ProtocolReadyTickets,
) -> ModelTicketParents:
    """Every parent the class walk needs, one level of the tree per read."""
    roots = {t for c in settings.classes for t in c.tickets}
    parents: dict[str, str | None] = {}
    unread: dict[str, str] = {}
    level = set(tickets) - {""}
    for _ in range(settings.ticket_max_depth):
        wanted = level - roots - parents.keys() - unread.keys()
        if not wanted:
            break
        answer = source.read(
            sorted(wanted), max_age_seconds=settings.ticket_max_age_seconds
        )
        parents.update(answer.parents)
        unread.update(answer.unread)
        level = {p for t in wanted if (p := answer.parents.get(t))}
    return ModelTicketParents(parents=parents, unread=unread)


__all__ = ["read_ticket_parents"]
