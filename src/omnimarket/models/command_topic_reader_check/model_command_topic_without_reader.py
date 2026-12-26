# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One command topic that has no reader."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCommandTopicWithoutReader(BaseModel):
    """A command topic that no contract reads, with the contracts that send it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(..., min_length=1)
    senders: tuple[str, ...]
    # Contracts that declare the topic as a reply to a request; empty for a request.
    reply_declared_by: tuple[str, ...] = ()
