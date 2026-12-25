# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One agent turn: a prompt in, the agent's answer out (OMN-28238)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


class AgentTurnError(RuntimeError):
    """The turn gave no answer; the message is a typed cause, never the agent's text."""


@runtime_checkable
class ProtocolAgentTurn(Protocol):
    def run(self, prompt: str) -> str:
        """The answer of one turn, or ``AgentTurnError``."""
        ...
