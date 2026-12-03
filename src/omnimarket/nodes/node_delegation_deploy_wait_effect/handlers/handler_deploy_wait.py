# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Hold the delegation wave while the dev deploy agent rolls a build on its lane (OMN-26043).

Scheduled run 46375081318 started at 07:36Z, six minutes after the agent accepted
a full build; the build replaced the dev runtime in the middle of the wave and
case I8 ended ``timeout``, case I4 ``runtime_shutdown``. The read is the agent's
own ``/health``: it publishes nothing and changes no case.

An agent that cannot be read is named and does not hold the wave: the probe must
not go red for a read of something it does not grade.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping

from omnimarket.nodes.node_delegation_deploy_wait_effect.models.model_deploy_wait import (
    ModelDeployWaitRequest,
    ModelDeployWaitVerdict,
)


def deploy_busy_reason(health: Mapping[str, object], *, lane: str) -> str | None:
    """Why the agent is rolling a build on ``lane``, or None when it is not.

    A job on another lane does not hold this lane's wave. A finished job whose
    post-terminal work is still settling does.
    """
    active = health.get("active_job")
    if isinstance(active, Mapping):
        job_lane = str(active.get("runtime_lane") or "")
        if job_lane in ("", lane):
            return (
                f"deploy job {active.get('correlation_id')} is in phase "
                f"{active.get('current_phase')} on lane {job_lane or lane}"
            )
    last = health.get("last_result")
    if isinstance(last, Mapping) and last.get("settling"):
        last_lane = str(last.get("runtime_lane") or "")
        if last_lane in ("", lane):
            return (
                f"deploy job {last.get('correlation_id')} is settling "
                f"({last.get('settling_stage')}) on lane {last_lane or lane}"
            )
    return None


class HandlerDeployWait:
    """Poll the agent until it rolls nothing on the lane, for at most the bound."""

    def __init__(
        self,
        fetch_health: Callable[[], Mapping[str, object]],
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        on_hold: Callable[[str], None] = lambda _reason: None,
    ) -> None:
        self._fetch_health = fetch_health
        self._clock = clock
        self._sleep = sleep
        self._on_hold = on_hold

    def handle(self, request: ModelDeployWaitRequest) -> ModelDeployWaitVerdict:
        started = self._clock()
        reads = 0
        while True:
            try:
                health = self._fetch_health()
            except (OSError, ValueError) as exc:
                return ModelDeployWaitVerdict(
                    quiet=True, detail=f"deploy agent unreadable: {exc}", reads=reads
                )
            reads += 1
            busy = deploy_busy_reason(health, lane=request.lane)
            if busy is None:
                return ModelDeployWaitVerdict(
                    quiet=True,
                    detail="deploy agent rolls nothing on the lane",
                    reads=reads,
                )
            if self._clock() - started >= request.bound_seconds:
                return ModelDeployWaitVerdict(
                    quiet=False,
                    detail=(
                        f"the dev build was still rolling after "
                        f"{int(request.bound_seconds)}s: {busy}"
                    ),
                    reads=reads,
                )
            self._on_hold(busy)
            self._sleep(request.poll_seconds)
