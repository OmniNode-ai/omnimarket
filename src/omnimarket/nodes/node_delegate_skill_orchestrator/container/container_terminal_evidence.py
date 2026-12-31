# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The terminal-evidence handler the in-process dispatch port asks (OMN-28794)."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_terminal_evidence import (
    HandlerTerminalEvidence,
)

TERMINAL_EVIDENCE: Final[HandlerTerminalEvidence] = HandlerTerminalEvidence()
