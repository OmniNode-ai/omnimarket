# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Starts node_superseded_run_cancel_effect for one repository (OMN-27690)."""

from __future__ import annotations

import asyncio
import time
from uuid import uuid4

from omnimarket.nodes.node_superseded_run_cancel_effect.handlers.handler_superseded_run_cancel import (
    HandlerSupersededRunCancel,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.models import (
    ModelSupersededRunSweepRequest,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.models import ModelSweepRun

# A timeout shorter than this is the tick's budget, not the node's.
NODE_TIMEOUT_S = 120.0


class RunnerCancelNode:
    """Runs the cancel node's handler for one repository within a timeout."""

    def __init__(self, cancel: HandlerSupersededRunCancel | None = None) -> None:
        self._cancel = cancel or HandlerSupersededRunCancel()

    async def run(self, repo: str, timeout_s: float) -> ModelSweepRun:
        start = time.monotonic()
        request = ModelSupersededRunSweepRequest(
            correlation_id=uuid4(), repo=repo, dry_run=False
        )
        try:
            result = await asyncio.wait_for(self._cancel.handle(request), timeout_s)
        except TimeoutError as exc:
            if timeout_s < NODE_TIMEOUT_S:
                return ModelSweepRun(capped=True, elapsed_s=_since(start))
            return ModelSweepRun(
                failure=f"{type(exc).__name__}: {exc}"[:240], elapsed_s=_since(start)
            )
        except Exception as exc:
            return ModelSweepRun(
                failure=f"{type(exc).__name__}: {exc}"[:240], elapsed_s=_since(start)
            )
        return ModelSweepRun(result=result, elapsed_s=_since(start))


def _since(start: float) -> float:
    return round(time.monotonic() - start, 2)
