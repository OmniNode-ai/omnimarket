# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolByokPlanChoice`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.handlers.handler_byok_plan_choice import HandlerByokPlanChoice
from omnimarket.nodes.node_model_setup_effect.protocols.protocol_byok_plan_choice import (
    ProtocolByokPlanChoice,
)

BYOK_PLAN_CHOICE: Final[ProtocolByokPlanChoice] = HandlerByokPlanChoice()
