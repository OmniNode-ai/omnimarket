# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request, result, policy and settings overlay of the hand-over check."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


class EnumHandoverVerdict(StrEnum):
    READY = "READY"
    NOT_READY = "NOT-READY"
    CANNOT_CHECK = "CANNOT-CHECK"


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
    direct_test_seconds: float | None = Field(
        default=None, ge=0, description="This repository's own direct_test_seconds."
    )
    pytest_args: tuple[str, ...] = ()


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
    checks: ModelRsdRepositoryChecks = ModelRsdRepositoryChecks()
    job_record: ModelRsdJobRecord | None = None
    origin_url: str = Field(
        default="",
        description="The worktree's origin URL, which names this repository.",
    )
    own_pull_request: str = Field(
        default="",
        description="This change's own pull request as [owner/]repo#n, when the caller names it.",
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
    unlisted: tuple[str, ...] = Field(
        default=(),
        description="One clause per given label that delivers lacks and delivered_by names.",
    )

    @property
    def line(self) -> str:
        """The last line printed. A CANNOT-CHECK says nothing about the change."""
        if self.verdict is EnumHandoverVerdict.NOT_READY:
            return f"RSD-HANDOVER NOT-READY item={self.item}"
        if self.verdict is EnumHandoverVerdict.CANNOT_CHECK:
            return f"RSD-HANDOVER CANNOT-CHECK why={self.why}"
        return "; ".join(("RSD-HANDOVER READY", *self.unlisted))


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
