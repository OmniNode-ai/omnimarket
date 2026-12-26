# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_closer_run_verdict_compute."""

from __future__ import annotations

from omnimarket.models.closer_run_verdict import (
    ModelCloserRunVerdictRequest,
    ModelCloserRunVerdictResult,
)


class NodeCompute:
    """Base class of the generated node."""


class CloserRunVerdict(NodeCompute):
    """Handler of the CloserRunVerdict node."""

    def handle(
        self, request: ModelCloserRunVerdictRequest
    ) -> ModelCloserRunVerdictResult:
        return decide(request)


def decide(request: ModelCloserRunVerdictRequest) -> ModelCloserRunVerdictResult:
    listed_ids = set(request.listed)
    unreached_ids = listed_ids & set(request.not_reached)
    errored_ids = (listed_ids & set(request.errors)) - unreached_ids
    checked_ids = listed_ids - unreached_ids - errored_ids
    checked = len(checked_ids)
    errored = len(errored_ids)
    unreached = len(unreached_ids)
    common_error: str | None = None
    if errored >= 2:
        unique_errors = {request.errors[eid] for eid in errored_ids}
        if len(unique_errors) == 1:
            common_error = unique_errors.pop()
    if not listed_ids:
        return ModelCloserRunVerdictResult(
            verdict="completed",
            reason="nothing_listed",
            checked=checked,
            errored=errored,
            unreached=unreached,
            common_error=common_error,
        )
    if checked == 0:
        return ModelCloserRunVerdictResult(
            verdict="failed",
            reason="none_checked",
            checked=checked,
            errored=errored,
            unreached=unreached,
            common_error=common_error,
        )
    if errored > 0:
        return ModelCloserRunVerdictResult(
            verdict="degraded",
            reason="some_errored",
            checked=checked,
            errored=errored,
            unreached=unreached,
            common_error=common_error,
        )
    if unreached > 0:
        return ModelCloserRunVerdictResult(
            verdict="degraded",
            reason="not_all_reached",
            checked=checked,
            errored=errored,
            unreached=unreached,
            common_error=common_error,
        )
    return ModelCloserRunVerdictResult(
        verdict="completed",
        reason="all_checked",
        checked=checked,
        errored=errored,
        unreached=unreached,
        common_error=common_error,
    )


__all__ = ["CloserRunVerdict"]
