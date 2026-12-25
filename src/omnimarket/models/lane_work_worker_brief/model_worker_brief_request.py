# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The red being worked, as the brief generator receives it (OMN-26698)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelWorkerBriefRequest(BaseModel):
    """One red change and the classifier's verdict on it; the worker brief is built from these fields only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workflow_id: str = Field(..., pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
    owner: str = Field(..., pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    repo: str = Field(..., pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    pr_number: int = Field(..., ge=1)
    ticket: str | None = Field(default=None, pattern=r"^OMN-[0-9]+$")
    head_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,40}$")
    check_name: str | None = Field(
        default=None,
        min_length=1,
        description="The failing check's name, when the start named one.",
    )
    verdict_event: str = Field(
        ..., min_length=1, description="The classifier's event name for the red."
    )
    verdict_class: str | None = Field(
        default=None,
        min_length=1,
        description="The classifier's event class (the red kind), when it named one.",
    )
    log_excerpt: str | None = Field(
        default=None, description="A short excerpt of the failing check's log."
    )
    worker_lane: str = Field(..., pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    attempt: int = Field(default=1, ge=1)


__all__: list[str] = ["ModelWorkerBriefRequest"]
