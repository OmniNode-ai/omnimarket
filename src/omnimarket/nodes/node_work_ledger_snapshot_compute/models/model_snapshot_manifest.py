# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the work-ledger snapshot manifest (OMN-19609, L14)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelSnapshotRow(BaseModel):
    """One row of work_ledger_rows as the snapshot reads it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str = Field(min_length=1)
    ledger_seq: int | None = None
    legacy_ordinal: int | None = None
    raw_row: str


class ModelSnapshotRequest(BaseModel):
    """Rows read from the live table or from a restored copy, and the live hash to compare."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot_seq: int = Field(ge=0)
    rows: list[ModelSnapshotRow]
    live_hash: str | None = None


class ModelSnapshotManifest(BaseModel):
    """The rows at or before snapshot_seq in the ordering contract, and their hash."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot_seq: int
    row_count: int
    ordered_row_ids: list[str]
    ordered_hash: str
    matches_live: bool | None = None
