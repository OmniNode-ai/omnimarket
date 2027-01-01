# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Concord relay's settings (OMN-17427): the contract's ``concord_relay`` block, then the file ``--settings`` names."""

from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_concord_relay import (
    ConcordRelayRefusalError,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_concord_relay import (
    ModelConcordRelayConfig,
)

from .handlers.handler_agent_message_read import client_settings

_BLOCK = "concord_relay"


def load_concord_relay_config(overlay: Path | None) -> ModelConcordRelayConfig:
    """The declared values with the overlay's keys laid over them; an unknown key or a bad value is refused."""
    merged = client_settings(
        _BLOCK,
        overlay,
        "concord_command_limits",
        "command_timeout_seconds",
        ConcordRelayRefusalError,
    )
    try:
        return ModelConcordRelayConfig.model_validate(merged)
    except ValidationError as exc:
        fields = sorted(
            {
                ".".join(str(part) for part in err["loc"])
                for err in exc.errors(include_input=False, include_context=False)
            }
        )
        raise ConcordRelayRefusalError(
            f"invalid relay settings: {', '.join(fields)}"
        ) from None
