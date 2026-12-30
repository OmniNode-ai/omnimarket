# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The steps a landing pass runs after its tick: the sweep shadow, then the contract heal (OMN-27690, OMN-27684).

Workflow code: the pass calls it inside its run, so it only awaits the step runner it is handed. A step that fails is
recorded and never fails the pass.
"""

from __future__ import annotations

from temporalio.exceptions import ActivityError, CancelledError

from omnimarket.models.superseded_run.model_superseded_run_sweep_shadow import (
    ModelSupersededRunSweepShadowRecord,
)
from omnimarket.nodes.node_landing_temporal_workflow.models.model_landing_temporal import (
    ModelLandingPassAfterRequest,
    ModelLandingPassAfterResult,
)


class HandlerLandingPassAfterSteps:
    """Run the plan's steps that follow the decided tick."""

    async def handle(
        self, request: ModelLandingPassAfterRequest
    ) -> ModelLandingPassAfterResult:
        plan, tick = request.plan, request.tick
        shadow: ModelSupersededRunSweepShadowRecord | None = None
        if plan.steps.sweep_shadow and tick is not None:
            try:
                shadow = ModelSupersededRunSweepShadowRecord.model_validate_json(
                    await request.step(
                        "sweep_shadow",
                        plan.steps.sweep_shadow,
                        None,
                        tick=tick,
                        timeout_seconds=plan.sweep_shadow_timeout_seconds,
                        max_attempts=plan.sweep_shadow_max_attempts,
                    )
                )
            except ActivityError as exc:
                if isinstance(exc.cause, CancelledError):
                    raise
                shadow = ModelSupersededRunSweepShadowRecord(
                    tick=tick,
                    step_key=f"{request.step_key_prefix}/sweep_shadow",
                    status="error",
                    detail=str(exc.cause)[:300],
                )
        healed = ""
        if plan.steps.contract_heal:
            try:
                healed = await request.step(
                    "contract_heal", plan.steps.contract_heal, None, tick=tick
                )
            except ActivityError as exc:
                if isinstance(exc.cause, CancelledError):
                    raise
                healed = f"error: {str(exc.cause)[:300]}"
        return ModelLandingPassAfterResult(sweep_shadow=shadow, contract_heal=healed)
