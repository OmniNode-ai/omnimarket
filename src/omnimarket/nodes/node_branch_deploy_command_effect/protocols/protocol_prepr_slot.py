# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pre-PR slot port of node_branch_deploy_command_effect (OMN-26637)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_branch_deploy_command_effect.models.model_prepr_slot_reading import (
    ModelPreprSlotReading,
)


class ProtocolPreprSlot(Protocol):
    """Brings a pre-PR slot up with the omnimarket pull request head composed over it.

    The deploy agent builds from its infra clone and stages omnimarket from dev tags only, so a pull request head
    of omnimarket runs on a slot (prepr_verify_lane.sh with --composed-omnimarket), never on the dev lane.
    """

    async def bring_up(
        self, *, pr_number: int, head: str, reason: str
    ) -> ModelPreprSlotReading: ...
