# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which implementation answers the orchestrator's step protocol in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_red_check_repair_orchestrator.protocols.protocol_red_check_step import (
    ProtocolRedCheckStep,
)
from omnimarket.nodes.node_red_check_repair_step_effect import (
    HandlerRedCheckRepairStep,
)

# One instance: the step handler keeps nothing between commands.
RED_CHECK_STEPS: Final[ProtocolRedCheckStep] = HandlerRedCheckRepairStep()

__all__ = ["RED_CHECK_STEPS"]
