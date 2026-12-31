# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One declared topic retention of a topic apply pass."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelTopicRetention(BaseModel):
    """One declared topic: what its contract declares, what the broker held, and what was done."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    declared_bytes: int
    broker_bytes: int
    action: Literal["raised", "unchanged", "kept_larger"]
