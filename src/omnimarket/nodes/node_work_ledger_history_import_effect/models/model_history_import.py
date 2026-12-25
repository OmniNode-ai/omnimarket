# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the work-ledger history import node (OMN-19609, plan task L3)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelHistoryImportRequest(BaseModel):
    """What the caller passes: the ledger files, the slice, and (to write) the database the import may touch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_path: str = Field(min_length=1, description="The live markdown ledger file.")
    archive_dir: str = Field(
        default="", description="Archive splits; empty means <ledger dir>/archive."
    )
    ledger_id: str = Field(default="rolling-work-ledger", min_length=1)
    since: str = Field(
        default="",
        description="First UTC day to import (YYYY-MM-DD); empty means all history.",
    )
    days: int = Field(
        default=0,
        ge=0,
        description="With since, how many UTC days; 0 means to the end.",
    )
    commit_every: int = Field(
        default=2000,
        ge=1,
        description="Rows per transaction; a rerun resumes after the committed windows.",
    )
    apply: bool = Field(
        default=False, description="Write the plan; without it the node only plans."
    )
    dsn_env: str = Field(
        default="",
        description="Name of the environment variable holding the database DSN (with apply).",
    )
    target_host: str = Field(
        default="",
        description="The exact host of a shared database to write; a dev or stability lane, never production.",
    )


class ModelHistoryImportResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["success", "failure"]
    exit_code: int
    state: Literal["PLANNED", "APPLIED", "REFUSED", "FAILED"]
    planned_rows: int = 0
    inserted_rows: int = 0
    parity_exact: bool | None = None
    log_line: str = ""
    error_message: str = ""
