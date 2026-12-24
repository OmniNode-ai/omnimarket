# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``node_landing_temporal_workflow`` overlay through (OMN-28211).

The landing pass node's contract declares the read-routing block of the controller tick and ships it off. A
deployment turns it on here, with the command that prints a reader token on its landing host; a field left out keeps
the contract's value. The command is a path and arguments, never a token.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelLandingReadRoutingSetting(BaseModel):
    """What a deployment sets of the tick's read routing; ``None`` keeps the contract's value."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool | None = None
    token_command: str | None = None


class ModelLandingTemporalOverlay(BaseModel):
    """The ``node_landing_temporal_workflow`` overlay."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_routing: ModelLandingReadRoutingSetting = ModelLandingReadRoutingSetting()
