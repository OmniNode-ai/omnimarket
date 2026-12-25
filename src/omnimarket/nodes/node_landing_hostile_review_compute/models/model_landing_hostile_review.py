# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the landing tick's spent Hostile Reviewer decision (OMN-20910)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ModelLandingHostileReviewRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    verdict: (
        str | None
    )  # ``blocked``, ``degraded_quorum``, or None when the reviewer's log gave none
    job: str | None  # the red Hostile Reviewer job id at this head
    head: str
    now: str  # UTC, %Y-%m-%dT%H:%M:%SZ
    slot_free: bool  # a reviewer slot is free this tick
    stale: dict[str, Any] = Field(
        default_factory=dict
    )  # the step memo for this PR: ``heads`` and ``at``
    memory: dict[str, Any] = Field(
        default_factory=dict
    )  # this decision's own memory from the last tick


class ModelLandingHostileReviewResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    step: str  # ``worker``, ``fresh``, ``wait`` or ``escalate``
    gate: str  # the worker gate a ``wait`` or ``escalate`` head holds; "" otherwise
    report: bool  # an ``escalate`` not yet reported at this head: one MSG to the orchestrator
    memory: dict[str, Any] = Field(
        default_factory=dict
    )  # ``job``, ``since``, ``reported_head``
