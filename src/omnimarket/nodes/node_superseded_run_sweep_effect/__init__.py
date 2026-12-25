# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_superseded_run_sweep_effect: one superseded-run sweep per repository a tick (OMN-27690)."""

from omnimarket.nodes.node_superseded_run_sweep_effect.handlers.handler_superseded_run_sweep import (
    HandlerSupersededRunSweep,
)

__all__: list[str] = ["HandlerSupersededRunSweep"]
