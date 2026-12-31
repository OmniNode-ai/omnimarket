# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build the ended and traced events of one code job (OMN-28279)."""

from __future__ import annotations

from typing import Literal

from omnimarket.models.model_code_job_event import (
    EnumCodeJobEnd,
    ModelCodeJobAttempt,
    ModelCodeJobCheckEnd,
    ModelCodeJobEnded,
    ModelCodeJobTraced,
)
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

    def handle(self, request: ModelCodeJobClose) -> ModelCodeJobClosed:
        planned = request.planned
        served = next((r for r in reversed(request.replies) if r.model), None)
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
            "cut_off_calls": sum(
                r.cut_off + r.earlier_cut_off for r in request.replies
            ),
        }
        ended = ModelCodeJobEnded.model_validate(base)
        traced = ModelCodeJobTraced.model_validate(
            {
                **base,
                "emitted_at": planned.observed_at,
                "caller_lane": request.caller_lane,
                "ticket": request.ticket,
                "attempts": tuple(
                    ModelCodeJobAttempt(
                        attempt=index + 1,
                        run_id=reply.run_id,
                        model=reply.model,
                        tokens_in=reply.tokens_in,
                        tokens_out=reply.tokens_out,
                        outcome=(
                            "cut_off"
                            if reply.cut_off
                            else "answered"
                            if reply.ok
                            else "invalid"
                        ),
                    )
                    for index, reply in enumerate(request.replies)
                ),
                "checks": tuple(
                    ModelCodeJobCheckEnd(
                        name=check.name,
                        status=check.status,
                        duration_ms=check.duration_ms,
                    )
                    for check in request.checks
                ),
            }
        )
        return ModelCodeJobClosed(ended=ended, traced=traced)
