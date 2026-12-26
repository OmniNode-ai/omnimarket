# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Construct the handler bound to node_umbrella_ticket_compute."""

from __future__ import annotations

from omnimarket.nodes.node_umbrella_ticket_compute.handlers.handler_umbrella_ticket import (
    HandlerUmbrellaTicket,
    umbrella_tickets,
)

__all__ = ["create_handler_umbrella_ticket", "read_umbrella_tickets"]


def create_handler_umbrella_ticket() -> HandlerUmbrellaTicket:
    """Build the node handler with its bound dependencies."""
    return HandlerUmbrellaTicket()


def read_umbrella_tickets() -> tuple[str, ...]:
    """The umbrella ticket set as the handler reads it, for a caller that reads it once and passes it on (OMN-28116)."""
    return tuple(sorted(umbrella_tickets()))
