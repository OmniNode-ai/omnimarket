# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Builds node_superseded_run_cancel_effect's handler, which the sweep starts."""

from __future__ import annotations

from omnimarket.models.superseded_run.model_superseded_run_sweep import (
    ModelSupersededRunSweepRequest,
    ModelSupersededRunSweepResult,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.handlers.handler_superseded_run_cancel import (
    HandlerSupersededRunCancel,
)


async def cancel_superseded_runs(
    request: ModelSupersededRunSweepRequest,
) -> ModelSupersededRunSweepResult:
    """One repository's cancel sweep by the cancel node."""
    cancel = HandlerSupersededRunCancel()
    return await cancel.handle(request)
