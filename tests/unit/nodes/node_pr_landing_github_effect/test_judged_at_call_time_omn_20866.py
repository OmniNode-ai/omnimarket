# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A builder's default judgment time is taken at the call, not at load (OMN-20866).

The landing node refuses a goal judgment older than its age limit on the real
clock. A time taken when a helper file is loaded ages with the test run, so a
slow run turned green tests red. Each test here moves the clock a helper reads,
long after that helper was loaded, and asks which time the helper used.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo
from uuid import UUID

import pytest

from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubMode,
    ModelGithubPrStateFact,
    ModelPrLandingGithubRequest,
)
from tests.unit.nodes.node_pr_landing_github_effect import (
    test_pr_landing_window_road_omn_28609 as road,
)
from tests.unit.nodes.node_pr_landing_github_effect.fake_transport import (
    load_scenario,
)
from tests.unit.nodes.node_pr_landing_orchestrator import _builders

pytestmark = pytest.mark.unit

_CALLED = datetime(2031, 3, 4, 5, 6, 7, tzinfo=UTC)


class _Clock:
    """Stands in for ``datetime`` in a helper module: ``now`` reads ``at``."""

    def __init__(self) -> None:
        self.at = _CALLED

    def now(self, tz: tzinfo) -> datetime:
        return self.at.astimezone(tz)


def _command() -> ModelPrLandingGithubRequest:
    scenario = load_scenario("arm_auto_merge_200")
    return ModelPrLandingGithubRequest.model_validate(
        {
            **scenario.command,
            "correlation_id": UUID("00000000-0000-0000-0000-000000020866"),
            "operation": scenario.operation,
            "mode": EnumPrLandingGithubMode.ENFORCE,
        }
    )


async def test_the_default_judgment_time_is_the_time_of_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _Clock()
    monkeypatch.setattr(_builders, "datetime", clock)
    command = _builders.bound(_command())
    assert command.goal_binding == _builders.bound(_command(), _CALLED).goal_binding
    # One time for a whole test: a second build and the row built later agree.
    clock.at = _CALLED + timedelta(minutes=1)
    assert _builders.bound(_command()) == command
    policy = ModelGithubPrStateFact.model_construct(base_ref="dev", base_sha="a" * 40)
    answer = await _builders.pending_command(command)(command, policy)
    assert answer.first is not None
    assert answer.first.row.goal is not None
    assert answer.first.row.goal.observed_at == _CALLED


def test_the_window_road_judges_at_the_time_of_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _Clock()
    monkeypatch.setattr(road, "datetime", clock)
    assert road.judgment().observed_at == _CALLED
    # One judgment for a whole test: the command is bound to exactly it.
    clock.at = _CALLED + timedelta(minutes=1)
    assert road.judgment().observed_at == _CALLED
