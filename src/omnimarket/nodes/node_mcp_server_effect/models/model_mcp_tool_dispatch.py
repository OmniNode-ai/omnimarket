# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of one admitted tools/call dispatched onto the bus."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    ModelMcpGrant,
    ModelMcpOverlay,
)


class ModelMcpToolDispatchRequest(BaseModel):
    """One tools/call: the caller's verified ids, the tool and its raw arguments."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_name: str = Field(..., min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)
    tenant_id: UUID
    agent_id: UUID
    grant: ModelMcpGrant | None = None
    overlay: ModelMcpOverlay | None = None


class ModelMcpToolDispatchResult(BaseModel):
    """The one result of a call: the node's typed reply, or an error text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_error: bool
    text: str
    structured_content: dict[str, Any] | None = None
