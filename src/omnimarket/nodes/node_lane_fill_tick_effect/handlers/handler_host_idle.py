# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which placement hosts took no lane while lines waited (OMN-28116 AC15).

Pure. The floor alarm counts lanes over the whole lab, so a host that placement refuses for every line is not seen while the
others run some: on 2026-12-22 one host of 80 cores stood without a lane from 20:00Z to 00:27Z and only a person's hourly
check found it. A host's idle time counts from when it last took or held a lane or from when lines began to wait, whichever is
later, so a host is never alarmed for a quiet queue, a full lab or slots that long lanes fill.
"""

from __future__ import annotations

from datetime import timedelta

from omnimarket.nodes.node_lane_fill_tick_effect.models.model_host_idle import (
    ModelHostIdleAlarm,
    ModelHostIdlePlan,
    ModelHostIdleRequest,
)


class HandlerHostIdle:
    def handle(self, request: ModelHostIdleRequest) -> ModelHostIdlePlan:
        recovered = tuple(
            host
            for host, at in request.alarmed.items()
            if host in request.taken_at and request.taken_at[host] > at
        )
        if not request.waiting:
            return ModelHostIdlePlan(recovered=recovered)
        since = request.waiting_since or request.now
        alarms: list[ModelHostIdleAlarm] = []
        for host in request.hosts:
            if host in request.alarmed and host not in recovered:
                continue
            taken = request.taken_at.get(host)
            idle_from = since if taken is None else max(since, taken)
            if request.now - idle_from < timedelta(seconds=request.after_s):
                continue
            minutes = int((request.now - idle_from).total_seconds() // 60)
            last = f"{taken:%Y-%m-%dT%H:%M:%SZ}" if taken else "none in the lookback"
            alarms.append(
                ModelHostIdleAlarm(
                    host=host,
                    detail=(
                        f"{host} has had no lane for {minutes} minutes while lines waited; last lane {last}; "
                        "the admission line of a lane placed since then says why placement refuses it"
                    ),
                )
            )
        return ModelHostIdlePlan(
            waiting_since=since, alarms=tuple(alarms), recovered=recovered
        )


__all__ = ["HandlerHostIdle"]
