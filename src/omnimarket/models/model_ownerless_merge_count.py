# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The named changes, request and result of the count of merged changes without an owner."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class ModelNamedMerge(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    merged_at: datetime | None
    first_owner: str | None


class ModelOwnerlessMergeCountComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state_read: bool
    now: datetime
    changes: tuple[ModelNamedMerge, ...]


class ModelOwnerlessMergeCountComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ownerless_merges: int | None
