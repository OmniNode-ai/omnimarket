# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declaration of a snapshot published in parts, one record per part value."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelSnapshotPartDeclaration(BaseModel):
    """How to split one snapshot row into parts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(..., description="Snapshot topic published in parts.")
    entries_column: str = Field(
        ..., description="Row column holding the entries to split."
    )
    part_field: str = Field(
        ..., description="Entry field whose value identifies a part."
    )
    total_column: str = Field(
        ..., description="Row column recomputed as the part total."
    )
    total_field: str = Field(..., description="Entry field summed into the part total.")


__all__ = ["ModelSnapshotPartDeclaration"]
