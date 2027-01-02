# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowLimits of the CI overflow decision."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.ci_overflow.enum_overflow_mode import EnumOverflowMode
from omnimarket.models.ci_overflow.model_overflow_job import ModelOverflowJob
from omnimarket.models.ci_overflow.model_overflow_workflow_limits import (
    ModelOverflowWorkflowLimits,
)


class ModelOverflowLimits(BaseModel):
    """ModelOverflowLimits record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: EnumOverflowMode
    jobs: tuple[ModelOverflowJob, ...]
    runner_hosts: tuple[str, ...] = Field(min_length=1)
    host_load_bar: float = Field(gt=0)
    host_pressure_bar: float | None = Field(gt=0)
    min_overloaded_hosts: int = Field(ge=1)
    overload_hold_seconds: int = Field(ge=0)
    host_reading_max_age_seconds: int = Field(gt=0)
    held_up_minutes: int = Field(gt=0)
    held_up_oldest_minutes: int
    held_up_runs: int = Field(ge=1)
    outside_runs_per_day: int = Field(ge=0, le=100)
    start_limit_seconds: int = Field(gt=0)
    finish_limit_seconds: int = Field(gt=0)
    caller_gone_seconds: int
    outside_lifetime_minutes: int
    look_every_seconds: int = Field(ge=60)
    price_micro_usd_per_minute: int = Field(ge=0)
    cost_micro_usd_per_day: int = Field(ge=0)
    keep_minutes: int
    workflow: ModelOverflowWorkflowLimits

    @model_validator(mode="after")
    def limits_hold_together(self) -> Self:
        workflow = self.workflow
        start = timedelta(seconds=self.start_limit_seconds)
        finish = timedelta(seconds=self.finish_limit_seconds)
        question = timedelta(seconds=workflow.question_limit_seconds)
        sleep = timedelta(seconds=workflow.sleep_seconds)
        look = timedelta(seconds=self.look_every_seconds)
        margin = timedelta(minutes=workflow.stop_margin_minutes)
        outside_limit = timedelta(minutes=workflow.outside_limit_minutes)
        waiting_limit = timedelta(minutes=workflow.limit_minutes)
        keys = [(job.repository, job.job_key) for job in self.jobs]
        prefixes = [job.report_prefix for job in self.jobs]
        impossible = {
            "jobs repeat a repository and job key": len(set(keys)) != len(keys),
            "jobs repeat a report prefix": len(set(prefixes)) != len(prefixes),
            "runner_hosts repeat": len(set(self.runner_hosts))
            != len(self.runner_hosts),
            "min_overloaded_hosts exceeds the runner hosts": self.min_overloaded_hosts
            > len(self.runner_hosts),
            "held_up_oldest_minutes is not above held_up_minutes": (
                self.held_up_oldest_minutes <= self.held_up_minutes
            ),
            "caller_gone_seconds is too short": timedelta(
                seconds=self.caller_gone_seconds
            )
            <= (sleep + question) + (sleep + question),
            "outside_lifetime_minutes is too short": timedelta(
                minutes=self.outside_lifetime_minutes
            )
            <= date.resolution + outside_limit + start,
            "keep_minutes is too short": timedelta(minutes=self.keep_minutes) <= start,
            "workflow.limit_minutes is too short": waiting_limit
            < (margin + margin)
            + (start + start)
            + finish
            + (look + look + look)
            + sleep
            + question,
            "workflow.outside_limit_minutes is below the finish limit": (
                outside_limit < finish
            ),
        }
        broken = [reason for reason, is_broken in impossible.items() if is_broken]
        if broken:
            raise ValueError("; ".join(broken))
        return self


__all__ = ["ModelOverflowLimits"]
