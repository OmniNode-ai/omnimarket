# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a placement that started nothing was the host's doing (OMN-27720).

Three answers are: no host took the line, the runner's own host cannot place, and a host's lane guard turned the start
away at its cap. Such a line goes back to waiting and spends no attempt. Every other answer is the line's own.
"""

from __future__ import annotations

from omnimarket.nodes.node_lab_fill_temporal_effect.enums.enum_runner_answer import (
    EnumRunnerExit,
    EnumRunnerWord,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_start_answer import (
    ModelStartAnswer,
    ModelStartAnswerRequest,
)

NO_HOST = EnumRunnerWord.NOT_PLACED.value
# The same status and prefix carry the runner's refusals of a line's own brief; no retry and no other host fixes those.
LINE_OWN_REFUSALS = (
    "REMOTE-LANE-INPUT-MISSING",
    "conflicting host prerequisites",
    "Required host must name",
    "Host-local inputs",
)


class HandlerStartAnswer:
    """One placement's answer in, whether the line goes back for the host's sake out."""

    def handle(self, request: ModelStartAnswerRequest) -> ModelStartAnswer:
        code, output = request.exit_code, request.output
        if (
            code == EnumRunnerExit.NOT_PLACED
            or f"exit={EnumRunnerExit.NOT_PLACED.value}" in output
        ):
            return ModelStartAnswer(released=True, reason=NO_HOST, stops_run=True)
        if code == EnumRunnerExit.UNSTARTED and EnumRunnerWord.GUARD_REFUSED in output:
            return ModelStartAnswer(released=True, reason=request.reason, waits=True)
        if EnumRunnerWord.PREREQUISITE_MISSING in output and not any(
            m in output for m in LINE_OWN_REFUSALS
        ):
            return ModelStartAnswer(
                released=True, reason=request.reason, stops_run=True
            )
        return ModelStartAnswer()


__all__ = ["NO_HOST", "HandlerStartAnswer"]
