# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract's declaration of an aggregate row that is kept under the message limit (OMN-26623)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelSnapshotRowBound(BaseModel):
    """One ``snapshot_row_bounds`` entry of the node contract.

    When the row's record would be over the producer's declared limit, whole
    groups of ``entries_column`` are left out, lowest ``group_field`` first.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(..., description="The aggregate exposure the bound applies to.")
    entries_column: str = Field(..., description="The row column holding the list.")
    group_field: str = Field(
        ...,
        description="The entry field that names its group; the highest values are kept.",
    )
    total_column: str = Field(..., description="The row column that totals the list.")
    total_field: str = Field(..., description="The entry field the total sums.")


__all__ = ["ModelSnapshotRowBound"]
