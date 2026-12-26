# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The history import's plan: what one node plans and another carries in its request (OMN-24239)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelHistoryRow(BaseModel):
    """One ledger row to import: its identity, its projection fields and its file order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    ledger_id: str
    row_ts: datetime
    row_type: str
    row_lane: str | None
    tickets: tuple[str, ...]
    raw_row: str
    legacy_ordinal: int = Field(
        ..., description="File order; 0 and below for the rows before the grammar."
    )
    file_key: str = Field(..., description="The split's file name, or 'live'.")
    first_line: int = Field(..., ge=1)
    log_only: bool = Field(
        default=False,
        description="A legacy or tool-internal row type the projection's parser refuses: "
        "kept in the log, folded into no state.",
    )


class ModelCitationEntry(BaseModel):
    """One ``ledger_line_citation`` row: a (file, generation, line) -> row_id."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_id: str
    file_key: str
    generation: int = Field(..., ge=0)
    line_no: int = Field(..., ge=1)
    row_id: str


class ModelCitationResolution(BaseModel):
    """What one ``<ledger>:<line>`` citation in an ACK or amends cell resolves to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    citing_row_id: str
    field: str
    file_key: str
    generation: int
    line_no: int
    row_id: str | None = Field(
        default=None,
        description="None when no such line existed when the citing row was written.",
    )


class ModelHistoryImportPlan(BaseModel):
    """Everything the import will write, computed from the files alone (pure)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_id: str
    rows: tuple[ModelHistoryRow, ...]
    citations: tuple[ModelCitationEntry, ...]
    resolutions: tuple[ModelCitationResolution, ...] = ()
    duplicate_rows: int = Field(
        ..., ge=0, description="Repeated row text; the first keeps its ordinal."
    )
    unprojectable_rows: tuple[str, ...] = Field(
        default=(),
        description="row_ids imported log-only: the projection's parser refuses their type.",
    )
    header_shifts: dict[int, int] = Field(
        default_factory=dict,
        description="Per live generation, lines the header differs from the current live file's.",
    )
    oldest_row_ts: datetime | None
    oldest_file_key: str | None
