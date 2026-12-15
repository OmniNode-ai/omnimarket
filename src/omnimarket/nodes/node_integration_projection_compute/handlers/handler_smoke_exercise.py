# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""After a build roll, send each changed node its declared smoke request (OMN-22478).

Pure: no clock, no state, no I/O. For a changed build tag, each merged change whose node declares a ``smoke_request``
becomes the command a reading lane publishes (the principal stays a ``settings:`` reference, never a value). One row
per merged change: ``ran`` when a run line followed, ``no-run-line`` when the command went out and none did,
``no-smoke-request`` when the node declares no cell or the payload is off its declared shape.
"""

from __future__ import annotations

from omnimarket.models.integration_reading import (
    EnumSmokeExerciseOutcome,
    ModelSmokeExerciseRequest,
    ModelSmokeExerciseResult,
    ModelSmokeExerciseRow,
    ModelSmokeTriggerRequest,
    ModelSmokeTriggerResult,
)
from omnimarket.nodes.node_integration_projection_compute.handlers.handler_smoke_trigger_step import (
    HandlerSmokeTriggerStep,
)


class HandlerSmokeExercise:
    """``handle(request) -> result``."""

    def handle(self, request: ModelSmokeExerciseRequest) -> ModelSmokeExerciseResult:
        if request.build_tag == request.previous_build_tag:
            return ModelSmokeExerciseResult(exercised=False, commands=(), rows=())
        step = HandlerSmokeTriggerStep()
        commands: list[ModelSmokeTriggerResult] = []
        rows: list[ModelSmokeExerciseRow] = []
        for change in request.changes:
            if change.smoke_request is None:
                rows.append(
                    ModelSmokeExerciseRow(
                        pr=change.pr,
                        node=change.node,
                        outcome=EnumSmokeExerciseOutcome.NO_SMOKE_REQUEST,
                        detail=f"{change.node} declares no smoke_request",
                    )
                )
                continue
            trigger = step.handle(
                ModelSmokeTriggerRequest(
                    node=change.node,
                    smoke_request=change.smoke_request,
                    payload=change.payload,
                    correlation_id=request.correlation_id,
                )
            )
            if not trigger.startable:
                rows.append(
                    ModelSmokeExerciseRow(
                        pr=change.pr,
                        node=change.node,
                        outcome=EnumSmokeExerciseOutcome.NO_SMOKE_REQUEST,
                        detail=trigger.refusal,
                    )
                )
                continue
            commands.append(trigger)
            ran = bool(change.run_line.strip())
            rows.append(
                ModelSmokeExerciseRow(
                    pr=change.pr,
                    node=change.node,
                    outcome=EnumSmokeExerciseOutcome.RAN
                    if ran
                    else EnumSmokeExerciseOutcome.NO_RUN_LINE,
                    detail=change.run_line if ran else "",
                )
            )
        return ModelSmokeExerciseResult(
            exercised=True, commands=tuple(commands), rows=tuple(rows)
        )


__all__ = ["HandlerSmokeExercise"]
