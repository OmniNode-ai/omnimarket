# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request, result, policy and settings overlay of the hand-over check."""

from __future__ import annotations

import math
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_hosted_command import (
    ModelRsdHostedCommand,
)


class EnumHandoverVerdict(StrEnum):
    READY = "READY"
    NOT_READY = "NOT-READY"
    CANNOT_CHECK = "CANNOT-CHECK"


class ModelRsdTestsOnChange(BaseModel):
    """Tests run when a change touches one of the listed paths."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    changed_globs: tuple[str, ...] = Field(
        min_length=1, description="Path globs that trigger these tests."
    )
    tests: tuple[str, ...] = Field(
        min_length=1, description="Tests run when a changed path matches."
    )


class ModelRsdRepositoryChecks(BaseModel):
    """What runs in one repository beside its contract checks and the tests of the change."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hook_stage: str = "manual"
    hooks: tuple[str, ...] = Field(
        default=(), description="Hooks of the stage only CI runs, by id."
    )
    commands: dict[str, tuple[str, ...]] = Field(
        default_factory=dict,
        description="Checks CI runs as a command of its own: a name and its arguments.",
    )
    tests: tuple[str, ...] = Field(
        default=(), description="Test files or single tests run for every change."
    )
    tests_on_change: tuple[ModelRsdTestsOnChange, ...] = Field(
        default=(),
        description="Tests run for a change that touches one of the paths.",
    )
    direct_test_seconds: float | None = Field(
        default=None, ge=0, description="This repository's own direct_test_seconds."
    )
    pytest_args: tuple[str, ...] = ()
    not_run: tuple[str, ...] = Field(
        default=(),
        description="Tests known to be left out of the check, each said as not run in the answer.",
    )


class ModelRsdJobRecord(BaseModel):
    """What the launcher told the job about its own CLAIM: its lane, and the host it runs on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = ""
    host: str = ""


class ModelRsdJobRecordNames(BaseModel):
    """The environment names under which a launcher tells a job who it is."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane_env: str = Field(min_length=1)
    host_env: str = Field(min_length=1)


class ModelRsdHandoverCheckRequest(BaseModel):
    """The ticket, the job's worktree, the base ref, and the settings the caller resolved."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(default_factory=uuid4)
    ticket: str = Field(pattern=r"^OMN-[0-9]+$")
    worktree: str
    base: str
    time_limit_s: float = Field(gt=0)
    output_tail_lines: int = Field(gt=0)
    workers: int = Field(gt=0)
    direct_test_seconds: float = Field(ge=0)
    heavy_test_seconds: float = Field(gt=0)
    ticket_bus_lane: str = Field(min_length=1)
    ticket_read_timeout_s: float = Field(gt=0)
    checks: ModelRsdRepositoryChecks | None = Field(
        default=None,
        description="This repository's entry; None is a repository with no entry.",
    )
    arm: str = Field(
        default="", description="The job's arm cell; only `none` gets a clause report."
    )
    clause_fault_time_limit_s: float | None = Field(default=None, gt=0)
    clause_faults_per_criterion_max: int | None = Field(default=None, gt=0)
    job_record: ModelRsdJobRecord | None = None
    origin_url: str = Field(
        default="",
        description="The worktree's origin URL, which names this repository.",
    )
    own_pull_request: str = Field(
        default="",
        description="This change's own pull request as [owner/]repo#n, when the caller names it.",
    )
    boundary_examples_file: str = Field(
        default="",
        description="The file the caller names for the boundary examples: a JSON list of "
        "criterion, real caller, input and observed answer. Empty names no file.",
    )
    boundary_examples_required: bool = Field(
        default=False,
        description="The settings record's yes or no; unset reads as not required.",
    )
    environment_own_bytes_ceiling_bytes: int | None = Field(
        default=None,
        description="The settings record's ceiling for the environment's own bytes; unset "
        "reads as not judged.",
    )


class ModelRsdBoundaryExample(BaseModel):
    """One boundary example the writer recorded: what ran, and what it answered.

    An empty or blank field counts as no example: the criterion stays missing. The check reads
    the record and never runs the example; the writer's words are all it holds.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    criterion: str = ""
    caller: str = ""
    input: str = ""
    observed_answer: str = ""


class ModelRsdOwedTest(BaseModel):
    """A test file the map or an edited node picked for this change and the check did not run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    seconds: float | None = Field(
        default=None, description="Its recorded seconds; absent when none are recorded."
    )


class ModelRsdHandoverCheckResult(BaseModel):
    """One verdict. NOT-READY names a failing item; CANNOT-CHECK names what refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    verdict: EnumHandoverVerdict
    item: str = ""
    why: str = ""
    tail: str = ""
    notes: tuple[str, ...] = ()
    seconds: int = 0
    clause_report: tuple[str, ...] = Field(
        default=(), description="The clause-fault lines; they carry no verdict."
    )

    owed: tuple[ModelRsdOwedTest, ...] | None = Field(
        default=None,
        description="Every test file picked for this change and not run here. It changes no "
        "verdict: a head with owed files is not called ready until each was run and named. "
        "Absent when the check ended before the tests were chosen.",
    )

    hosted: tuple[ModelRsdHostedCommand, ...] | None = Field(
        default=None,
        description="Every test command of a hosted job of the tree, each ran, owed or not for "
        "this change. It changes no verdict. Absent when the check ended before the tests were "
        "chosen.",
    )

    line: str = Field(
        description="The last line printed: the verdict, the failing item or what refused. A READY "
        "line also names each given label that delivers lacks and delivered_by names. A "
        "CANNOT-CHECK says nothing about the change. It names each owed hosted test command after "
        "hosted-owed=<count>, and ends with owed=<count>, or owed=not-selected.",
    )


class ModelRsdHandoverCheckPolicy(BaseModel):
    """The contract's defaults, and the overlay that overrides them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    time_limit_s: float = Field(gt=0)
    overlay_id: str
    output_tail_lines: int = Field(gt=0)
    workers: int = Field(gt=0)
    direct_test_seconds: float = Field(ge=0)
    heavy_test_seconds: float = Field(gt=0)
    ticket_bus_lane: str = Field(min_length=1)
    ticket_read_timeout_s: float = Field(gt=0)
    repositories: dict[str, ModelRsdRepositoryChecks] = Field(default_factory=dict)
    # Held by the settings store only; the contract names them and gives no value.
    clause_fault_time_limit_s: float | None = Field(default=None, gt=0)
    clause_faults_per_criterion_max: int | None = Field(default=None, gt=0)
    boundary_examples_required: bool = False
    environment_own_bytes_ceiling_bytes: int | None = None
    job_record: ModelRsdJobRecordNames


class ModelRsdHandoverCheckOverlay(BaseModel):
    """The settings store's override of the hand-over check; a repository named here is replaced whole."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    time_limit_s: float | None = Field(default=None, gt=0)
    workers: int | None = Field(default=None, gt=0)
    direct_test_seconds: float | None = Field(default=None, ge=0)
    heavy_test_seconds: float | None = Field(default=None, gt=0)
    repositories: dict[str, ModelRsdRepositoryChecks] = Field(default_factory=dict)
    clause_fault_time_limit_s: float | None = Field(default=None, gt=0)
    clause_faults_per_criterion_max: int | None = Field(default=None, gt=0)
    boundary_examples_required: bool | None = None
    environment_own_bytes_ceiling_bytes: int | None = Field(default=None, gt=0)

    # A clause limit of the wrong type or not above zero reads as unread: it ends only the
    # clause report, and the check's other settings are taken as stored.
    @field_validator("clause_fault_time_limit_s", mode="before")
    @classmethod
    def _readable_seconds(cls, value: object) -> object:
        if not isinstance(value, int | float) or isinstance(value, bool):
            return None
        return value if 0 < value < math.inf else None

    @field_validator(
        "clause_faults_per_criterion_max",
        "environment_own_bytes_ceiling_bytes",
        mode="before",
    )
    @classmethod
    def _readable_count(cls, value: object) -> object:
        if type(value) is not int or value <= 0:
            return None
        return value

    # A yes or no of another type reads as unset: the record never turns required by a
    # value its type does not name.
    @field_validator("boundary_examples_required", mode="before")
    @classmethod
    def _readable_yes_or_no(cls, value: object) -> object:
        return value if type(value) is bool else None
