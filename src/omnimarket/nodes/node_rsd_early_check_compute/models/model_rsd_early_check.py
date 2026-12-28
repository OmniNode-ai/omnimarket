# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Start papers of one job and what a check before the start says about them (OMN-28584).

Every field of the papers may be absent, and absent is a value of its own: nothing is fetched and
no newer copy stands in for a missing one.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumEarlyVerdict(StrEnum):
    AGREES = "agrees"
    CONTRADICTION = "contradiction"
    PENDING = "pending"
    WARNING = "warning"
    NOT_APPLICABLE = "not_applicable"
    NOT_JUDGED = "not_judged"
    NOT_SCORABLE = "not_scorable"


class EnumEarlyQuestion(StrEnum):
    DUPLICATE_LABEL = "duplicate_label"
    UNKNOWN_LABEL = "unknown_label"
    CONTINUED_SET = "continued_set"
    BASE_GREEN = "base_green"
    UNBOUND_CRITERIA = "unbound_criteria"
    INVALID_MAPPING = "invalid_mapping"


class EnumWorkKind(StrEnum):
    CHANGE = "change"
    DELIVERED = "delivered"
    MAINTENANCE = "maintenance"
    TEST_ONLY = "test_only"


class ModelBaseControl(BaseModel):
    """What one criterion's command did at the base. The check runs nothing: this is its input."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(min_length=1)
    command: str = Field(min_length=1, description="The job's own control command.")
    ran_command: str | None = Field(default=None, description="The command run.")
    at_commit: str | None = None
    tests_selected: int | None = Field(default=None, ge=0)
    exit_code: int | None = None
    work_kind: EnumWorkKind | None = None


class ModelStartPapers(BaseModel):
    """One job as it stood at its start."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str = Field(min_length=1)
    ticket_id: str | None = None
    job_text: str | None = None
    ticket_text: str | None = None
    ticket_revision: str | None = None
    base_commit: str | None = None
    continued: bool = False
    pinned_head: str | None = None
    continued_contract: str | None = Field(
        default=None, description="Contract text at the pinned head."
    )
    stated_reason: str | None = Field(
        default=None,
        description="The job's reason for claiming fewer or other labels.",
    )
    change_sensitive_labels: tuple[str, ...] | None = Field(
        default=None,
        description="Labels the job marks as needing a before-from-after control.",
    )
    controls: tuple[ModelBaseControl, ...] = ()
    rendered_contract: str | None = Field(
        default=None, description="A contract rendered for this job; stage B only."
    )


class ModelEarlyFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    question: EnumEarlyQuestion
    verdict: EnumEarlyVerdict
    labels: tuple[str, ...] = ()
    reason: str = ""


class ModelEarlyCheckResult(BaseModel):
    """Findings only: no overall verdict, and the job's claim is returned as it was read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    claimed_labels: tuple[str, ...] = ()
    findings: tuple[ModelEarlyFinding, ...]
