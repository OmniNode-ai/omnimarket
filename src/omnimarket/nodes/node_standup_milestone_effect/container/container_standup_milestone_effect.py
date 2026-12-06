# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler factories for node_standup_milestone_effect."""

from __future__ import annotations

from omnimarket.nodes.node_standup_milestone_effect.handlers.handler_standup_milestone import (
    Fetch,
    HandlerStandupMilestone,
    LedgerFetch,
    LinearFetch,
    Runner,
)

__all__ = ["create_handler_standup_milestone"]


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
