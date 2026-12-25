# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A branch deploy the deploy agent would reject is refused to the publisher, with a reason it can read (OMN-26781).

Measured on the lab dev agent (2026-11-30): the pr-form command for omnimarket#6933 carried that pull request's head
as ``git_ref``. The agent holds the build repository's clone only (``git_ref`` is its pin on that one repository; the
siblings stage from their own dev heads), so it rejected the command as ``not_a_merged_ref`` at 23:13Z, after holding
it behind its load gate. Nothing reached its job store, and this node had already answered ``published``. A command
the agent cannot build is now a typed refusal before anything is published.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_branch_deploy_command_effect.handlers.handler_branch_deploy_command import (
    BUILD_REPOSITORY,
    HandlerBranchDeployCommand,
)
from tests.nodes.node_branch_deploy_command_effect.support import (
    SIGNING_ENV,
    SIGNING_KEY,
    FakeBus,
    overlay,
    request,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SIGNING_ENV, SIGNING_KEY)


async def test_unbuildable_ref_refused_sibling_pr_head() -> None:
    """A sibling repository's pull request head is refused, naming the build repository, and nothing is published."""
    bus = FakeBus()
    handler = HandlerBranchDeployCommand(event_bus=bus, overlay=overlay())
    result = await handler.handle(request(mode="deploy", repo="omnimarket"))

    assert result.status == "refused"
    assert bus.published == []
    assert BUILD_REPOSITORY in result.detail
    assert "omnimarket" in result.detail
    assert "not_a_merged_ref" in result.detail


async def test_unbuildable_ref_control_build_repository_still_published() -> None:
    """Known good: the build repository's own pull request head is published as before."""
    bus = FakeBus()
    handler = HandlerBranchDeployCommand(event_bus=bus, overlay=overlay())
    result = await handler.handle(request(mode="deploy", repo=BUILD_REPOSITORY))

    assert result.status == "published"
    assert len(bus.published) == 1
    assert json.loads(bus.published[0][2])["open_pr"].startswith(f"{BUILD_REPOSITORY}#")


async def test_unbuildable_ref_control_image_pinned_rollback_published() -> None:
    """A rollback pinned to an image is not built from a clone, so a sibling repository's label does not refuse it."""
    bus = FakeBus()
    handler = HandlerBranchDeployCommand(event_bus=bus, overlay=overlay())
    result = await handler.handle(
        request(
            mode="rollback",
            repo="omnimarket",
            image_ref="registry.example/omni:rollback",
        )
    )

    assert result.status == "published"
    assert len(bus.published) == 1
