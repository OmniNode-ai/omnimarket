# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the Codex hook registration handler from a command line (OMN-28967)."""

from __future__ import annotations

from omnimarket.nodes.node_codex_hook_registration_effect.handlers.handler_codex_hook_registration import (
    HandlerCodexHookRegistration,
    run_command_line,
)

if __name__ == "__main__":
    raise SystemExit(run_command_line(HandlerCodexHookRegistration()))
