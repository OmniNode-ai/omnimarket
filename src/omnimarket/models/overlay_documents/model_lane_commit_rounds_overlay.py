# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document of the lab job's commit check rounds, read from the settings store (OMN-28393).

A lab job's commit check stops at ``round_ceiling`` finished rounds, even when each round failed at a new place. The number
lives only in the store (no contract default, no file). The key is optional in the document so the first set creates the
record; the caller refuses while it is absent.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

LANE_COMMIT_ROUNDS_OVERLAY_ID = "lane_commit_rounds"


class ModelLaneCommitRoundsOverlay(BaseModel):
    """The ceiling on commit check rounds of one lab job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    round_ceiling: int | None = Field(default=None, ge=1, strict=True)


__all__ = [
    "LANE_COMMIT_ROUNDS_OVERLAY_ID",
    "ModelLaneCommitRoundsOverlay",
]
