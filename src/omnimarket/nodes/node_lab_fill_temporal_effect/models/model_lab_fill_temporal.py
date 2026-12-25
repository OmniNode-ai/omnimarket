# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab fill workflow's plan (its start input) and result."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLabFillTemporalPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    task_queue: str
    plan_argv: tuple[str, ...] = Field(min_length=1)
    launch_argv: tuple[str, ...] = Field(min_length=1)
    max_attempts: int = Field(default=2, ge=1)
    retry_initial_seconds: int = Field(default=10, ge=1)
    activity_timeout_seconds: int = Field(default=900, ge=1)
    # Added to the environment of both step processes (the worker unit leaves the lab-fill tick's variables out).
    step_env: dict[str, str] = Field(default_factory=dict)


class ModelLabFillRunResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    workflow_id: str
    plan_output: str
    launch_output: str
