# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Expected dispatches and their observations -> one verdict per expected event (OMN-26337).

A dispatch passes only with a typed output or a typed error, answered inside its deadline, with
no orphaned dispatch. The expected events drive the judgement, so an event nothing was observed
for is a dispatch that never returned and fails.
"""

from __future__ import annotations

from omnimarket.nodes.node_handler_exercise_verdict_compute.models.model_handler_exercise_verdict import (
    EnumDispatchAnswer,
    EnumDispatchFailure,
    ModelDispatchObservation,
    ModelDispatchVerdict,
    ModelExpectedDispatch,
    ModelHandlerExerciseVerdictRequest,
    ModelHandlerExerciseVerdictResult,
)


def _failures(
    expected: ModelExpectedDispatch, observed: ModelDispatchObservation | None
) -> tuple[EnumDispatchFailure, ...]:
    if observed is None:
        return (EnumDispatchFailure.NEVER_RETURNED,)
    found: list[EnumDispatchFailure] = []
    if observed.answer is EnumDispatchAnswer.NO_ANSWER:
        found.append(EnumDispatchFailure.NEVER_RETURNED)
    else:
        if observed.answer is EnumDispatchAnswer.UNTYPED_ERROR:
            found.append(EnumDispatchFailure.UNTYPED_ERROR)
        if observed.elapsed_ms is None or observed.elapsed_ms > expected.deadline_ms:
            found.append(EnumDispatchFailure.DEADLINE_MISSED)
    if observed.orphaned:
        found.append(EnumDispatchFailure.ORPHANED_DISPATCH)
    return tuple(found)


class HandlerHandlerExerciseVerdict:
    """Compute handler: the pass rule over every expected dispatch."""

    def handle(
        self, request: ModelHandlerExerciseVerdictRequest
    ) -> ModelHandlerExerciseVerdictResult:
        observed = {o.event_id: o for o in request.observed}
        verdicts: list[ModelDispatchVerdict] = []
        for expected in request.expected:
            failures = _failures(expected, observed.get(expected.event_id))
            verdicts.append(
                ModelDispatchVerdict(
                    event_id=expected.event_id,
                    passed=not failures,
                    failures=failures,
                )
            )
        return ModelHandlerExerciseVerdictResult(
            passed=bool(verdicts) and all(v.passed for v in verdicts),
            verdicts=tuple(verdicts),
        )
