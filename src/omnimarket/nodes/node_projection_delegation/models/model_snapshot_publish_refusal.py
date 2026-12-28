# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed failure of an aggregate snapshot refused for its size (OMN-26623)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelSnapshotPublishRefusal(BaseModel):
    """What the dead-letter record states when a snapshot is too large to publish."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot_topic: str = Field(..., description="The topic the snapshot was for.")
    tenant_id: str = Field(..., description="The tenant the snapshot describes.")
    correlation_id: str = Field(
        ..., description="The source event whose write caused the publish."
    )
    reason: str = Field(..., description="The refusal, with the size and the limit.")


__all__ = ["ModelSnapshotPublishRefusal"]
