# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A hand-built command is judged when it is built, not when the helpers load.

A full suite imports the shared builders at collection and may run a test more
than the judgment age limit later; an import-time judgment is then refused.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubMode,
    ModelGithubPrStateFact,
    ModelPrLandingGithubRequest,
)
from tests.unit.nodes.node_pr_landing_github_effect.fake_transport import (
    load_scenario,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    bound,
    pending_command,
)

pytestmark = pytest.mark.unit


async def test_a_bound_command_is_judged_at_the_time_it_is_built() -> None:
    scenario = load_scenario("arm_auto_merge_200")
    raw = ModelPrLandingGithubRequest.model_validate(
        {
            **scenario.command,
            "correlation_id": "00000000-0000-0000-0000-000000020866",
            "operation": scenario.operation,
            "mode": EnumPrLandingGithubMode.ENFORCE,
        }
    )
    body = scenario.exchanges[0].response.body
    assert body is not None
    policy_read = ModelGithubPrStateFact.from_policy_read(body)

    before = datetime.now(UTC)
    command = bound(raw)
    answer = await pending_command(command)(command, policy_read)

    assert answer.first is not None, answer.refusal
    goal = answer.first.row.goal
    assert goal is not None
    assert goal.observed_at >= before
