# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A hand-built landing command is judged when the test builds it (OMN-28116).

A goal judgment has an age limit. The builders once took its time when they were
imported, so a test reached late in a long shard was refused as stale.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from uuid import UUID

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


async def test_the_judgment_is_made_after_the_import_not_at_it() -> None:
    scenario = load_scenario("arm_auto_merge_200")
    unbound = ModelPrLandingGithubRequest.model_validate(
        {
            **scenario.command,
            "correlation_id": UUID("00000000-0000-0000-0000-000000028116"),
            "operation": scenario.operation,
            "mode": EnumPrLandingGithubMode.ENFORCE,
        }
    )
    time.sleep(0.01)
    built_from = datetime.now(UTC)
    command = bound(unbound)
    policy_read = ModelGithubPrStateFact.from_policy_read(
        scenario.exchanges[0].response.body or {}
    ).model_copy(update={"base_ref": "dev", "base_sha": "a" * 40})

    answer = await pending_command(command)(command, policy_read)

    assert answer.first is not None
    assert answer.first.row.goal is not None
    assert answer.first.row.goal.observed_at >= built_from
