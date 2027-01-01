# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the lab notice-uses decision (OMN-28708)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelLabNotice(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str
    tools: tuple[str, ...]


class ModelLabNoticeUsesAnswer(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    uses: tuple[bool, ...]
    wait_allowed: bool


class ModelLabNoticeUsesRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    own_lane: str | None
    wait_asked: bool
    notices: tuple[ModelLabNotice, ...]


class ModelLabNoticeUsesResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    notice_uses: ModelLabNoticeUsesAnswer
