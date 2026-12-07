# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Admit one tool call on the same rule that lists the tool.

A call is admitted only for a tool the caller's list holds, so a tool the caller cannot
see refuses a direct call too. The refusal is one name whatever the cause (unknown tool,
overlay denial, missing grant, node not ACTIVE) and discloses none of them. The admitted
route carries the owning node's declared command and reply topics; the server's bus
dispatch starts from it.
"""

from __future__ import annotations

from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tools_list import (
    HandlerMcpToolsList,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    ModelMcpToolCallAdmission,
    ModelMcpToolCallRequest,
    ModelMcpToolsListRequest,
)
from omnimarket.nodes.node_mcp_server_effect.models.refusal import (
    EnumMcpServerRefusal,
    McpServerRefusalError,
)


class HandlerMcpToolCallAdmission:
    """Eligibility for a call is eligibility for the list: one rule, two uses."""

    def __init__(self, tools_list: HandlerMcpToolsList | None = None) -> None:
        self._tools_list = (
            tools_list if tools_list is not None else HandlerMcpToolsList()
        )

    def handle(self, request: ModelMcpToolCallRequest) -> ModelMcpToolCallAdmission:
        listing = self._tools_list.handle(
            ModelMcpToolsListRequest(overlay=request.overlay, grant=request.grant)
        )
        for tool in listing.tools:
            if tool.tool_name == request.tool_name:
                return ModelMcpToolCallAdmission(route=tool)
        raise McpServerRefusalError(
            EnumMcpServerRefusal.TOOL_NOT_LISTED,
            f"tool {request.tool_name!r} is not in this caller's list",
        )
