# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who sends, marks and reads one topic."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCommandTopicFacts(BaseModel):
    """Contracts, by label, that touch one topic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(..., min_length=1)
    sent_by: tuple[str, ...] = ()
    marked_read_elsewhere_by: tuple[str, ...] = ()
    read_by: tuple[str, ...] = ()
    reply_declared_by: tuple[str, ...] = ()
