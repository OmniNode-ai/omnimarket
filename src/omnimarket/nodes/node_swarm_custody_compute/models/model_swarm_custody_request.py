# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One swarm's root, agents and handoff tokens, read at one instant."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.models.swarm_custody import (
    ModelHandoffToken,
    ModelSwarmAgent,
    ModelSwarmRoot,
)


class ModelSwarmCustodyRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    root: ModelSwarmRoot
    agents: tuple[ModelSwarmAgent, ...] = ()
    tokens: tuple[ModelHandoffToken, ...] = ()
    as_of: AwareDatetime
