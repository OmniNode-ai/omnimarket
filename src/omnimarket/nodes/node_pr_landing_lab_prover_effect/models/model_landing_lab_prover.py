# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the landing lab prover step (OMN-27689).

The lab prover state (leases, FAIL verdicts, PASS memory, backoff) travels in the request and leaves in
``next_state``; the caller keeps it in the settings store or the database, never in a file on one host.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.landing_decision import ModelLandingDraftStep


class ModelLandingLabProverRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    state: dict[str, Any]
    prs: list[dict[str, Any]] = Field(default_factory=list)
    now: str
    ledger_path: str
    lab_repos: list[
        str
    ]  # the repositories that get a prover, from the caller's overlay
    pending: dict[str, str] = Field(default_factory=dict)
    queued: list[str] = Field(default_factory=list)
    passed: dict[str, list[str]] = Field(default_factory=dict)
    labels: dict[str, list[str]] = Field(default_factory=dict)
    skip_repos: list[str] = Field(default_factory=list)
    draft_steps: tuple[ModelLandingDraftStep, ...] = Field(
        default=(),
        description=(
            "The decision's planned draft steps (OMN-27838). The whole test run and Lab line steps join their "
            "repository's prover job, each naming its step."
        ),
    )


class ModelLabOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    subject: str
    lease_id: int
    outcome: str
    detail: str = ""


class ModelLandingLabProverResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcomes: list[ModelLabOutcome] = Field(default_factory=list)
    next_state: dict[str, Any]
    live: list[str] = Field(default_factory=list)
    fails: int = 0
    backoff: int = 0
    error: str = ""
