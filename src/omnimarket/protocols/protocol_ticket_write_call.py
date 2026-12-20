# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ticket command port shared by the closer's reader and writer."""

from typing import Protocol

from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest


class ProtocolTicketWriteCall(Protocol):
    """One request published to the ticket write node and its terminal event awaited."""

    def __call__(self, request: ModelTicketWriteRequest) -> ModelScmTerminal: ...
