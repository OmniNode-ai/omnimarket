# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build the ended and traced events of one code job (OMN-28279)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from omnimarket.models.model_code_job_event import (
    EnumCodeJobEnd,
    ModelCodeJobAttempt,
    ModelCodeJobCheckEnd,
    ModelCodeJobEnded,
    ModelCodeJobTraced,
)
from omnimarket.models.model_delegated_code_edit import ModelTurnReply
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_code_job_close import (
    ModelCodeJobClose,
    ModelCodeJobClosed,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    EnumCodeEditStatus,
)

__all__ = ["HandlerCodeJobClose"]


class HandlerCodeJobClose:
    """One pure build of the two closing events of one code job."""

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["COMPUTE"]:
        return "COMPUTE"

    @staticmethod
    def ended_status(
        status: EnumCodeEditStatus, replies: Sequence[ModelTurnReply]
    ) -> EnumCodeEditStatus:
        """``cut_off`` when the last model call the job needed was cut off by time.

        A passed job stays passed, and a fault of the environment stays one.
        """
        kept = (EnumCodeEditStatus.ACCEPTED, EnumCodeEditStatus.INFRA_ERROR)
        if status in kept or not replies or not replies[-1].cut_off:
            return status
        return EnumCodeEditStatus.CUT_OFF

    def handle(self, request: ModelCodeJobClose) -> ModelCodeJobClosed:
        planned = request.planned
        served = next((r for r in reversed(request.replies) if r.model), None)
        # Every call in the order it was asked, with the turn whose question it asked.
        calls: list[tuple[int, ModelTurnReply]] = []
        for turn, reply in enumerate(request.replies, start=request.first_turn):
            asked = [reply]
            while (earlier := asked[-1].retried) is not None:
                asked.append(earlier)
            calls.extend((turn, call) for call in reversed(asked))
        end = {
            EnumCodeEditStatus.ACCEPTED: EnumCodeJobEnd.PASSED,
            EnumCodeEditStatus.CUT_OFF: EnumCodeJobEnd.CUT_OFF,
        }.get(request.status, EnumCodeJobEnd.FAILED)
        base = {
            "correlation_id": planned.correlation_id,
            "observed_at": planned.observed_at,
            "size_of_work": planned.size_of_work,
            "functions_to_write": planned.functions_to_write,
            "limit_used": planned.limit_used,
            "fit": planned.fit,
            "number_of_parts": planned.number_of_parts,
            "model_key": served.model if served else "",
            "backend_id": served.backend_id if served else "",
            "parent_tests": "not_run"
            if not request.checks
            else (
                "passed"
                if all(c.status == "passed" for c in request.checks)
                else "failed"
            ),
            "end": end,
            "status": request.status,
            "final_tests": request.final_tests,
            "cut_off_calls": sum(call.cut_off for _, call in calls),
        }
        ended = ModelCodeJobEnded.model_validate(base)
        traced = ModelCodeJobTraced.model_validate(
            {
                **base,
                "emitted_at": planned.observed_at,
                "segment": request.segment,
                "caller_lane": request.caller_lane,
                "ticket": request.ticket,
                "attempts": tuple(
                    ModelCodeJobAttempt(
                        attempt=index + 1,
                        turn=turn,
                        run_id=call.run_id,
                        correlation_id=call.correlation_id,
                        model=call.model,
                        tokens_in=call.tokens_in,
                        tokens_out=call.tokens_out,
                        outcome=(
                            "cut_off"
                            if call.cut_off
                            else "answered"
                            if call.ok
                            else "invalid"
                        ),
                    )
                    for index, (turn, call) in enumerate(calls)
                ),
                "checks": tuple(
                    ModelCodeJobCheckEnd(
                        name=check.name,
                        status=check.status,
                        duration_ms=check.duration_ms,
                    )
                    for check in request.checks
                ),
                "other_checks": tuple(
                    ModelCodeJobCheckEnd(
                        name=check.name,
                        status=check.status,
                        duration_ms=check.duration_ms,
                        turn=turn,
                    )
                    for turn, check in request.other_checks
                ),
            }
        )
        return ModelCodeJobClosed(ended=ended, traced=traced)
