# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative entry point for the standup milestone reading."""

from pathlib import Path

from omnimarket.nodes.node_standup_milestone_effect.handlers.handler_standup_milestone import (
    HandlerStandupMilestone,
)


class NodeStandupMilestoneEffect(HandlerStandupMilestone):
    """Declarative entry point for the standup milestone reading."""

    contract_path = Path(__file__).with_name("contract.yaml")
