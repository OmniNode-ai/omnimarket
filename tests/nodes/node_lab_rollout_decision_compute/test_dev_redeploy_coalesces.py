# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Merges that land in one window give one recreate of the lab dev runtime (OMN-27109 AC1).

The lab dev runtime is recreated by the lab rollout moving it to a new image tag. The window is one firing of the lab
dev build schedule: it reads the dev head as it is when it fires, so the merges before it are one build, and the
rollout tick rolls at most once, straight to the newest tag.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.handlers.lab_dev_build_decision import extras_fingerprint
from omnimarket.models.lab_dev_build import (
    EnumDevBuildAction,
    ModelDevBuild,
    ModelLabDevBuildDecisionRequest,
    ModelLabDevBuildDecisionResult,
)
from omnimarket.nodes.node_lab_dev_build_decision_compute.handlers.handler_lab_dev_build_decision import (
    HandlerLabDevBuildDecision,
)
from omnimarket.nodes.node_lab_rollout_decision_compute.handlers.handler_lab_rollout_decision import (
    HandlerLabRolloutDecision,
)
from omnimarket.nodes.node_lab_rollout_decision_compute.models import (
    ModelLabRolloutDecisionRequest,
    ModelWorkloadImage,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
NAMESPACE = "lab-ns"
BASE = "20260615T0900Z-0000base"
RUNNING = "20260615T1000Z-aaaa1111"
MERGED_HEADS = ("1" * 40, "2" * 40, "3" * 40)


def _build(
    head: str, newest_build: ModelDevBuild | None
) -> ModelLabDevBuildDecisionResult:
    return HandlerLabDevBuildDecision().handle(
        ModelLabDevBuildDecisionRequest(
            head=head,
            extras=(),
            base_tag=BASE,
            newest_build=newest_build,
            api_tags=(BASE,),
            now=NOW,
        )
    )


def _rolls_to(registry: tuple[str, ...], running: str) -> str | None:
    roll = (
        HandlerLabRolloutDecision()
        .handle(
            ModelLabRolloutDecisionRequest(
                registry_tags=registry,
                workload_images=(ModelWorkloadImage(image="runtime", tag=running),),
                now=NOW,
                namespace=NAMESPACE,
            )
        )
        .roll
    )
    return None if roll is None else roll.to_tag


def test_dev_redeploy_coalesces_merges_of_one_window_into_one_recreate() -> None:
    """Three merges before the schedule fires: one build of the newest head, one roll, then none."""
    built = _build(MERGED_HEADS[-1], None)
    assert built.action is EnumDevBuildAction.BUILD

    again = _build(
        MERGED_HEADS[-1],
        ModelDevBuild(
            tag=built.tag,
            head=MERGED_HEADS[-1],
            extras=extras_fingerprint(()),
            base=BASE,
        ),
    )
    assert again.action is EnumDevBuildAction.SKIP

    registry = (RUNNING, built.tag)
    assert _rolls_to(registry, RUNNING) == built.tag
    assert _rolls_to(registry, built.tag) is None


def test_dev_redeploy_coalesces_builds_waiting_for_one_tick_into_one_recreate() -> None:
    """Two builds pushed before the rollout ticks: one roll to the newest, none through the older one."""
    older = "20260615T1100Z-bbbb2222"
    newest = "20260615T1130Z-cccc3333"
    registry = (RUNNING, older, newest)

    assert _rolls_to(registry, RUNNING) == newest
    assert _rolls_to(registry, newest) is None
