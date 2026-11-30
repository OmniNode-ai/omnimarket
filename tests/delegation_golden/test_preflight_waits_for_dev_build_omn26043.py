# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The nightly does not start its wave into a dev build that is still rolling (OMN-26043).

Scheduled run 46375081318 (2026-11-30, 07:36Z, dev, gating leg) failed case I8
with ``terminal: expected 'failed', got 'timeout'``. The same sha passed when
dispatched at 07:41Z. The dev deploy agent accepted build 5f0a4831 (scope full)
at 07:30:06Z and finished it at 07:45:35Z, and the dev runtime was replaced in
between: the lane's rows show no delegation at all from 07:39:24Z to 07:44:38Z,
and case I4 ended ``runtime_shutdown`` at 07:45:42Z. The dispatch run started at
07:54Z, after the build, and met no restart.

The preflight now reads the deploy agent's own health and holds the wave until
the agent has no job on the graded lane and no job still settling. It waits for
a bounded time, then fails with the named cause. It never skips a case and never
changes what a case expects.
"""

from __future__ import annotations

from scripts.ci import preflight_delegation_lane as preflight

IDLE: dict[str, object] = {
    "state": "idle",
    "active_job": None,
    "last_result": {"status": "success", "settling": False, "runtime_lane": "dev"},
}
BUILDING: dict[str, object] = {
    "state": "busy",
    "active_job": {
        "correlation_id": "5f0a4831-422c-41ca-b487-6302bb0d05db",
        "current_phase": "runtime",
        "runtime_lane": "dev",
    },
    "last_result": {"status": "success", "settling": False, "runtime_lane": "dev"},
}
SETTLING: dict[str, object] = {
    "state": "idle",
    "active_job": None,
    "last_result": {
        "status": "success",
        "settling": True,
        "settling_stage": "readiness",
        "runtime_lane": "dev",
    },
}
OTHER_LANE_BUILDING: dict[str, object] = {
    "state": "busy",
    "active_job": {
        "correlation_id": "aaaaaaaa-0000-4000-8000-000000000000",
        "current_phase": "runtime",
        "runtime_lane": "other",
    },
    "last_result": None,
}


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_idle_agent_is_quiet() -> None:
    assert preflight.deploy_busy_reason(IDLE, lane="dev") is None


def test_positive_control_a_running_dev_build_is_busy_and_named() -> None:
    reason = preflight.deploy_busy_reason(BUILDING, lane="dev")
    assert reason is not None
    assert "5f0a4831-422c-41ca-b487-6302bb0d05db" in reason
    assert "runtime" in reason


def test_positive_control_a_settling_dev_build_is_busy() -> None:
    reason = preflight.deploy_busy_reason(SETTLING, lane="dev")
    assert reason is not None
    assert "settling" in reason


def test_another_lanes_build_does_not_hold_the_dev_wave() -> None:
    assert preflight.deploy_busy_reason(OTHER_LANE_BUILDING, lane="dev") is None


def test_wave_waits_for_the_build_then_goes() -> None:
    clock = _Clock()
    reads = [BUILDING, BUILDING, SETTLING, IDLE]
    seen: list[dict[str, object]] = []

    def fetch() -> dict[str, object]:
        seen.append(reads[len(seen)])
        return seen[-1]

    verdict = preflight.wait_for_quiet_deploy_agent(
        fetch,
        lane="dev",
        bound_seconds=1500,
        poll_seconds=30,
        clock=clock,
        sleep=clock.sleep,
    )
    assert verdict.quiet is True
    assert len(seen) == 4
    assert clock.now == 90


def test_positive_control_a_build_that_never_ends_fails_with_its_name() -> None:
    clock = _Clock()
    verdict = preflight.wait_for_quiet_deploy_agent(
        lambda: BUILDING,
        lane="dev",
        bound_seconds=120,
        poll_seconds=30,
        clock=clock,
        sleep=clock.sleep,
    )
    assert verdict.quiet is False
    assert "5f0a4831-422c-41ca-b487-6302bb0d05db" in verdict.detail
    assert clock.now <= 120 + 30


def test_an_unreadable_agent_is_named_and_does_not_hold_the_wave() -> None:
    clock = _Clock()

    def unreachable() -> dict[str, object]:
        raise OSError("connection refused")

    verdict = preflight.wait_for_quiet_deploy_agent(
        unreachable,
        lane="dev",
        bound_seconds=120,
        poll_seconds=30,
        clock=clock,
        sleep=clock.sleep,
    )
    assert verdict.quiet is True
    assert "unreadable" in verdict.detail
    assert "connection refused" in verdict.detail


def test_the_agent_is_declared_for_the_dev_lane_only() -> None:
    assert preflight.deploy_agent_url(lane="dev", host="labhost") == (
        "http://labhost:8098"
    )
    assert preflight.deploy_agent_url(lane="other", host="labhost") is None
