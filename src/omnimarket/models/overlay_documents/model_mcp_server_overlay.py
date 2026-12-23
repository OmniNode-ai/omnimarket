# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the MCP server's allow list through (OMN-26846)."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


class ModelMcpServerOverlay(BaseModel):
    """The ``node_mcp_server_effect`` overlay document: the tool names the server may list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed_tools: tuple[Annotated[str, StringConstraints(min_length=1)], ...]


__all__ = ["ModelMcpServerOverlay"]
