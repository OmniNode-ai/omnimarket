# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the work-ledger history import node (OMN-19609, plan task L3)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.nodes.node_projection_work_ledger.models.model_work_ledger_history import (
    ModelHistoryImportPlan,
)


class ModelHistoryImportRequest(BaseModel):
    """What the caller passes: the ledger files, the slice, and (to write) the database the import may touch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_path: str = Field(
        default="",
        description="The live markdown ledger file; empty when the request carries the plan.",
    )
    plan: ModelHistoryImportPlan | None = Field(
        default=None,
        description="Rows already planned on the host that holds the files (OMN-24239), so "
        "the runtime writes them with no file of its own.",
    )
    archive_dir: str = Field(
        default="", description="Archive splits; empty means <ledger dir>/archive."
    )
    split_into: str = Field(
        default="",
        description="A directory: write one request per window of the plan there, each "
        "carrying its rows, and touch no database (OMN-24239).",
    )
    rows_per_request: int = Field(
        default=200, ge=1, description="With split_into, the rows one request carries."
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

    @model_validator(mode="after")
    def _one_source_of_rows(self) -> ModelHistoryImportRequest:
        if bool(self.ledger_path) == (self.plan is not None):
            raise ValueError("give exactly one of ledger_path and plan")
        if self.plan is not None and (self.archive_dir or self.since or self.days):
            raise ValueError(
                "a carried plan is already sliced: no archive_dir, since or days"
            )
        return self


class ModelHistoryImportResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["success", "failure"]
    exit_code: int
    state: Literal["PLANNED", "SPLIT", "APPLIED", "REFUSED", "FAILED"]
    planned_rows: int = 0
    requests_written: int = 0
    inserted_rows: int = 0
    parity_exact: bool | None = None
    file_sha256: str = Field(
        default="", description="Hash of the planned rows as the files hold them."
    )
    database_rows: int | None = None
    database_sha256: str = Field(
        default="", description="Hash of the same rows as read back after an apply."
    )
    log_line: str = ""
    error_message: str = ""
