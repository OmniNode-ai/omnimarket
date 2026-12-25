# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``ticket_source`` key of the selection overlay: the filters passed to the ticket service (OMN-26762).

The adapter is not named here: the settings store's ``node_lab_fill_ticket_feed`` value names it."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLabFillTicketSource(BaseModel):
    """The filters the fill passes to ``ProtocolTicketService.list_tickets``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # Retired: an overlay file that still carries the key is read and the value ignored; the settings store names the adapter.
    adapter: str | None = None
    assignee: str = Field(min_length=1)
    labels: tuple[str, ...] = ()
    status_types: tuple[str, ...] = ()
    limit: int = Field(default=250, ge=1)


__all__ = ["ModelLabFillTicketSource"]
