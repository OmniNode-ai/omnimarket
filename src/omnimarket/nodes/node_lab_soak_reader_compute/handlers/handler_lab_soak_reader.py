# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Count the continuous healthy hours of the digests under soak, without I/O (OMN-27237).

The clock restarts at any unhealthy container, red check, change of the slot's digests, or a
telemetry gap over telemetry_gap_seconds; an observation older than observation_max_age_seconds
counts no hours (a stale green reading is not evidence). Time after the last observation is
never counted.
"""

from __future__ import annotations

from omnimarket.nodes.node_lab_soak_reader_compute.models import (
    ModelLabSoakObservation,
    ModelLabSoakReaderRequest,
    ModelLabSoakReaderResult,
)

_SECONDS_PER_HOUR = 3600


def _break_reason(
    observation: ModelLabSoakObservation, digests: tuple[str, ...]
) -> str:
    if observation.digests != digests:
        return "digests_changed"
    if not observation.containers_healthy:
        return "unhealthy"
    if not observation.checks_green:
        return "red_check"
    return ""


class HandlerLabSoakReader:
    """Read the soak hours from the slot's observations."""

    def handle(self, request: ModelLabSoakReaderRequest) -> ModelLabSoakReaderResult:
        observations = sorted(request.observations, key=lambda o: o.observed_at)
        if not observations:
            return ModelLabSoakReaderResult(
                hours=0.0, reset_reason="no_observation", reset_at=request.now
            )
        clock_start = request.started_at
        previous = request.started_at
        reason = ""
        reset_at = 0
        last_break = ""
        for observation in observations:
            last_break = ""
            if observation.observed_at - previous > request.telemetry_gap_seconds:
                clock_start = reset_at = observation.observed_at
                reason = "telemetry_gap"
            broken = _break_reason(observation, request.digests)
            if broken:
                clock_start = reset_at = observation.observed_at
                reason = last_break = broken
            previous = observation.observed_at
        if last_break:
            return ModelLabSoakReaderResult(
                hours=0.0, reset_reason=last_break, reset_at=reset_at
            )
        if request.now - previous > request.observation_max_age_seconds:
            return ModelLabSoakReaderResult(
                hours=0.0, reset_reason="stale_observation", reset_at=request.now
            )
        return ModelLabSoakReaderResult(
            hours=(previous - clock_start) / _SECONDS_PER_HOUR,
            reset_reason=reason,
            reset_at=reset_at,
        )
