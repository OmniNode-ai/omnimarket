# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which agents and tokens were admitted, and why the rest were refused."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from omnimarket.models.swarm_custody import ModelSwarmCustodyRefusal


class ModelSwarmCustodyResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    root_id: UUID
    admitted_agent_ids: tuple[UUID, ...] = ()
    accepted_token_agent_ids: tuple[UUID, ...] = ()
    refusals: tuple[ModelSwarmCustodyRefusal, ...] = ()
