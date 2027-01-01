# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The waker's settings (OMN-28238): the contract's ``agent_wake`` block, then the file ``--settings`` names."""

from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_wake import (
    AgentWakeRefusalError,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_wake import (
    ModelAgentWakeConfig,
)

from .handlers.handler_agent_message_read import client_settings

_BLOCK = "agent_wake"


def load_agent_wake_config(overlay: Path | None) -> ModelAgentWakeConfig:
    """The declared values with the overlay's keys laid over them; an unknown key or a bad value is refused."""
    merged = client_settings(
        _BLOCK,
        overlay,
        "agent_wake_command_limits",
        "turn_timeout_seconds",
        AgentWakeRefusalError,
    )
    try:
        return ModelAgentWakeConfig.model_validate(merged)
    except ValidationError as exc:
        fields = sorted(
            {
                ".".join(str(part) for part in err["loc"])
                for err in exc.errors(include_input=False, include_context=False)
            }
        )
        raise AgentWakeRefusalError(
            f"invalid waker settings: {', '.join(fields)}"
        ) from None
