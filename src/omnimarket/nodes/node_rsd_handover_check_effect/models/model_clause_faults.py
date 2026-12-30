# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The clause file, the request and the report of the clause-fault reading (OMN-28559)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

_SHA40 = r"^[0-9a-f]{40}$"
_SHA256 = r"^[0-9a-f]{64}$"


class ModelClauseFault(BaseModel):
    """One planted fault: the one place in ``file`` that reads ``find`` reads ``replace``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file: str = Field(min_length=1)
    find: str = Field(min_length=1)
    replace: str


class ModelClause(BaseModel):
    """One clause in the ticket's own words, with its fault or with none (unproven)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(min_length=1)
    fault: ModelClauseFault | None = None
    item: str = Field(default="", description="The bound evidence item to go red.")
    test: str = Field(default="", description="The intended test's node id.")
    assertion: str = Field(
        default="",
        description="Text of the one assert statement of the test file that states this clause.",
    )

    @model_validator(mode="after")
    def _a_fault_names_what_must_go_red(self) -> ModelClause:
        if self.fault is not None and not (self.item and self.test and self.assertion):
            raise ValueError("a fault names its item, test and assertion")
        return self


class ModelClauseCriterion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(min_length=1)
    revision: str = Field(pattern=_SHA256)
    clauses: tuple[ModelClause, ...]


class ModelClauseFile(BaseModel):
    """The file a ticket contract names under ``clause_faults`` with its digest."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1]
    head: str = Field(pattern=_SHA40)
    criteria: tuple[ModelClauseCriterion, ...]


class ModelClauseFileRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    file: str = Field(min_length=1)
    sha256: str = Field(pattern=_SHA256)


class ModelClauseFaultRequest(BaseModel):
    """The job's worktree, the arm of the job, and the limits the caller read from the store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(default_factory=uuid4)
    ticket: str = Field(pattern=r"^OMN-[0-9]+$")
    worktree: str
    arm: str = ""
    fault_time_limit_s: float | None = Field(default=None, gt=0)
    faults_per_criterion_max: int | None = Field(default=None, gt=0)
    budget_s: float = Field(ge=0)


class ModelClauseFaultReport(BaseModel):
    """The printed lines and the totals. It carries no verdict."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    lines: tuple[str, ...] = ()
    caught: int = 0
    not_caught: int = 0
    unproven: int = 0
