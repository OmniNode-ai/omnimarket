# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The records of swarm custody: a root, agents tied to parents, narrowing tokens."""

from __future__ import annotations

import json
from decimal import Decimal
from enum import StrEnum
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
)

from omnimarket.models.broker_acl import ModelBrokerAclGrant

_NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
_Budget = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
_SWARM_NAMESPACE = uuid5(NAMESPACE_URL, "onex:swarm-custody")


def derive_agent_id(parent_id: UUID, name: str) -> UUID:
    """The id of the agent called name under parent_id (a root id or an agent id)."""
    return uuid5(parent_id, name)


class EnumSwarmCustodyRefusal(StrEnum):
    ROOT_EXPIRED = "root_expired"
    UNKNOWN_PARENT = "unknown_parent"
    AGENT_ID_MISMATCH = "agent_id_mismatch"
    DUPLICATE_AGENT = "duplicate_agent"
    UNKNOWN_AGENT = "unknown_agent"
    DUPLICATE_TOKEN = "duplicate_token"
    WRONG_ISSUER = "wrong_issuer"
    PARENT_HOLDS_NO_TOKEN = "parent_holds_no_token"
    TOKEN_EXPIRED = "token_expired"
    SCOPE_WIDENED = "scope_widened"
    BUDGET_WIDENED = "budget_widened"
    EXPIRY_WIDENED = "expiry_widened"


class ModelSwarmRoot(BaseModel):
    """What one swarm was started with. Nothing under it can hold more."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    launcher: _NonBlank
    purpose: _NonBlank
    tenant: _NonBlank
    budget_lane_hours: _Budget
    expires_at: AwareDatetime
    scope: tuple[ModelBrokerAclGrant, ...] = ()

    # A plain property: a computed field would be dumped and then refused on the way back in.
    @property
    def root_id(self) -> UUID:
        key = [self.tenant, self.launcher, self.purpose, self.expires_at.timestamp()]
        return uuid5(_SWARM_NAMESPACE, json.dumps(key))


class ModelSwarmAgent(BaseModel):
    """One agent and the parent (root or agent) its id is derived from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: _NonBlank
    parent_id: UUID
    agent_id: UUID


class ModelHandoffToken(BaseModel):
    """What a parent hands to one child agent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: UUID
    parent_id: UUID
    scope: tuple[ModelBrokerAclGrant, ...]
    budget_lane_hours: _Budget
    expires_at: AwareDatetime


class ModelSwarmCustodyRefusal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: EnumSwarmCustodyRefusal
    agent_id: UUID
