# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two transports the review request effect sends through."""

from __future__ import annotations

from typing import Protocol


class ProtocolSlackSender(Protocol):
    """Posts into an existing private Slack conversation; returns the permalink."""

    def send(self, conversation_id: str, text: str) -> str: ...


class ProtocolLedgerAppender(Protocol):
    """Appends one pre-formed row to the rolling ledger."""

    def append(self, row: str) -> None: ...
