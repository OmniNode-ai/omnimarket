# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide whether the lab dev build has an omnimarket dev head to build (OMN-27641, OMN-27109).

Pure: no clock read and no state. A build is asked for, or else it waits until the declared interval has passed since
the last dev build. It is pushed under ``<UTC stamp>-<head sha8>``, the shape
``omnimarket.handlers.lab_rollout_decision`` ranks, so the lab rollout moves the lab dev namespace to it on its own tick.
The runtime and onex-api images ship under one tag, so a base with no onex-api image of its own tag holds the build.

Inside the interval the answer is wait, also for unchanged inputs: the steps after this decision may turn a skip into a
build when the infra runtime base or the onex-api source moved, and never a wait. A merge alone starts no build.

The lab base build lays an infra runtime base for each infra dev head. While the head has none, the dev build waits,
so a merge to each of the two repositories gives one build and one roll, not two. That wait is measured from the head's
commit time and ends after the declared seconds, so a base build that failed cannot stop the dev build.
"""

from __future__ import annotations

from datetime import UTC

from omnimarket.handlers.lab_dev_build_decision import (
    STAMP_FORMAT,
    LabDevBuildError,
    extras_fingerprint,
)
from omnimarket.handlers.lab_rollout_decision import build_time
from omnimarket.models.lab_dev_build import (
    EnumDevBuildAction,
    ModelLabDevBuildDecisionRequest,
    ModelLabDevBuildDecisionResult,
)


class HandlerLabDevBuildDecision:
    """Build on request, or on the first scheduled poll after the interval."""

    def handle(
        self, request: ModelLabDevBuildDecisionRequest
    ) -> ModelLabDevBuildDecisionResult:
        return decide_lab_dev_build(request)


def decide_lab_dev_build(
    request: ModelLabDevBuildDecisionRequest,
) -> ModelLabDevBuildDecisionResult:
    """The node's decision, also called by its command."""
    from omnimarket.nodes.node_lab_dev_build_decision_compute import BUILD_INTERVAL

    def answer(
        action: EnumDevBuildAction, reason: str, tag: str = ""
    ) -> ModelLabDevBuildDecisionResult:
        return ModelLabDevBuildDecisionResult(
            action=action,
            reason=reason,
            head=request.head,
            tag=tag,
            base_tag=request.base_tag,
            extras=request.extras,
        )

    if request.base_tag not in request.api_tags:
        return answer(
            EnumDevBuildAction.HOLD,
            f"the base {request.base_tag} has no onex-api image of that tag, "
            "so the pair cannot be built",
        )
    infra = request.infra
    if (
        infra is not None
        and not any(tag.endswith(f"-{infra.head}") for tag in infra.base_tags)
        and (request.now - infra.head_committed_at).total_seconds() < infra.wait_seconds
    ):
        return answer(
            EnumDevBuildAction.WAIT,
            f"the infra base of {infra.head[:10]} is not pushed yet",
        )

    demand = request.demand
    if demand is not None and demand.head != request.head:
        return answer(
            EnumDevBuildAction.WAIT,
            f"the requested head {demand.head[:10]} differs from dev {request.head[:10]}",
        )
    built = request.newest_build
    if demand is None and built is not None:
        last_build = build_time(built.tag)
        if last_build is None:
            raise LabDevBuildError("cannot read the newest dev build time")
        if request.now - last_build < BUILD_INTERVAL:
            return answer(
                EnumDevBuildAction.WAIT,
                f"waiting for the scheduled interval after dev build {built.tag}",
            )
    if (
        built is not None
        and built.head == request.head
        and built.extras == extras_fingerprint(request.extras)
        and built.base == request.base_tag
    ):
        return answer(
            EnumDevBuildAction.SKIP, f"already built as {built.tag}", built.tag
        )

    stamp = request.now.astimezone(UTC).strftime(STAMP_FORMAT)
    reason = (
        f"{demand.source} requested dev head {request.head[:10]}"
        if demand is not None
        else f"scheduled build of dev head {request.head[:10]}"
    )
    return answer(EnumDevBuildAction.BUILD, reason, f"{stamp}-{request.head[:8]}")


__all__: list[str] = ["HandlerLabDevBuildDecision", "decide_lab_dev_build"]
