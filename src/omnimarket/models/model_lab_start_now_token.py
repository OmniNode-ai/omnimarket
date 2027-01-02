# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_lab_start_now_token."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelNodeLabStartNowTokenRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    wait_asked: int | None
    host_tools: tuple[str, ...]


class ModelNodeLabStartNowTokenResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    token: str | None
