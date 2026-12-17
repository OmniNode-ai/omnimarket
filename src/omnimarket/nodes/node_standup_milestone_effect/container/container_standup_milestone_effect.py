# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler factories for node_standup_milestone_effect."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from omnimarket.nodes.node_standup_milestone_effect.handlers.handler_standup_milestone import (
    Fetch,
    HandlerStandupMilestone,
    LedgerFetch,
    LinearFetch,
    Runner,
)
from omnimarket.nodes.node_standup_milestone_effect.models import (
    ModelStandupMilestoneRequest,
)

__all__ = ["create_handler_standup_milestone", "read_p0"]


def create_handler_standup_milestone(
    runner: Runner | None = None,
    fetch: Fetch | None = None,
    linear: LinearFetch | None = None,
    ledger: LedgerFetch | None = None,
) -> HandlerStandupMilestone:
    """Build the handler with its default readers (gh, an HTTP GET, Linear's GraphQL, the caller's ledger reader), or the ones given."""
    return HandlerStandupMilestone(
        runner=runner, fetch=fetch, linear=linear, ledger=ledger
    )


def read_p0(env: Mapping[str, str]) -> dict[str, Any]:
    """The P0 section of the milestone answer for ``env``, so a caller in another node never imports this node's models."""
    result = create_handler_standup_milestone().handle(
        ModelStandupMilestoneRequest(env=dict(env))
    )
    return dict(result.p0)
