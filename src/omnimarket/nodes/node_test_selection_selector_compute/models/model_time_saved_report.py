# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The narrowed-against-full report over a sample of pull request runs of seven days.

Every figure is a sum or a mean over the runs the report lists. The model recomputes each one from those runs
and refuses a figure that differs, so a committed report cannot state a value its own rows do not give. Every
sample size is a required field.
"""

from __future__ import annotations

import datetime
import math

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from omnimarket.nodes.node_test_selection_selector_compute.models.model_stage_savings_report import (
    ModelPrSavingsRow,
)
from omnimarket.nodes.node_test_selection_selector_compute.models.model_test_selection_record import (
    EnumSelectionKind,
)

_PLACES = 6
_TOLERANCE = 1e-6


class ModelSampledPull(BaseModel):
    """A merged pull request the sample holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_number: int = Field(ge=1)
    merged_at: AwareDatetime


class ModelTimeSavedReportRequest(BaseModel):
    """The sample and the rows ``report_stage_savings`` read for it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    window_days: int = Field(ge=1)
    window_end: AwareDatetime
    #: Pull requests merged in the window, of which ``pulls`` is every ``sample_every``-th.
    population_count: int = Field(ge=1)
    sample_every: int = Field(ge=1)
    pulls: tuple[ModelSampledPull, ...] = Field(min_length=1)
    rows: tuple[ModelPrSavingsRow, ...] = Field(min_length=1)


class ModelTimeSavedRun(BaseModel):
    """One counted pull request run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_number: int = Field(ge=1)
    head_sha: str
    merged_at: AwareDatetime
    run_id: int = Field(ge=1)
    run_attempt: int = Field(ge=1)
    kind: EnumSelectionKind
    #: Seconds of the executed selection by the durations file, not a measured wall time.
    test_seconds: float = Field(ge=0)
    #: Minutes between the run's creation and its last update.
    ci_minutes: float = Field(ge=0)


class ModelTimeSavedUnread(BaseModel):
    """A sampled pull request with no countable run; it is in no figure."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_number: int = Field(ge=1)
    reason: str = Field(min_length=1)


class ModelTimeSavedGroup(BaseModel):
    """The counted runs of one kind: how many, which, and their sums and means."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sample_size: int = Field(ge=0)
    run_ids: tuple[int, ...]
    test_seconds_total: float = Field(ge=0)
    test_seconds_per_run: float | None = Field(ge=0)
    ci_minutes_total: float = Field(ge=0)
    ci_minutes_per_pr: float | None = Field(ge=0)

    @classmethod
    def from_runs(
        cls, runs: tuple[ModelTimeSavedRun, ...], kind: EnumSelectionKind
    ) -> ModelTimeSavedGroup:
        held = [run for run in runs if run.kind is kind]
        count = len(held)
        seconds = math.fsum(run.test_seconds for run in held)
        minutes = math.fsum(run.ci_minutes for run in held)
        return cls(
            sample_size=count,
            run_ids=tuple(run.run_id for run in held),
            test_seconds_total=round(seconds, _PLACES),
            test_seconds_per_run=round(seconds / count, _PLACES) if count else None,
            ci_minutes_total=round(minutes, _PLACES),
            ci_minutes_per_pr=round(minutes / count, _PLACES) if count else None,
        )


class ModelTimeSavedReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    window_days: int = Field(ge=1)
    window_start: AwareDatetime
    window_end: AwareDatetime
    population_count: int = Field(ge=1)
    sample_every: int = Field(ge=1)
    sample_size: int = Field(ge=1)
    runs: tuple[ModelTimeSavedRun, ...]
    unread: tuple[ModelTimeSavedUnread, ...]
    #: The counted runs the share is taken over.
    narrowed_share_sample_size: int = Field(ge=0)
    narrowed_share: float | None = Field(ge=0, le=1)
    narrowed: ModelTimeSavedGroup
    full: ModelTimeSavedGroup

    @model_validator(mode="after")
    def _figures_equal_the_listed_runs(self) -> ModelTimeSavedReport:
        if self.window_end - self.window_start != datetime.timedelta(
            days=self.window_days
        ):
            raise ValueError("the window differs from window_days")
        if any(
            not self.window_start <= run.merged_at <= self.window_end
            for run in self.runs
        ):
            raise ValueError("a run's pull request merged outside the window")
        if len({run.run_id for run in self.runs}) != len(self.runs):
            raise ValueError("a run id is listed twice")
        pulls = [run.pr_number for run in self.runs]
        pulls += [row.pr_number for row in self.unread]
        if len(set(pulls)) != len(pulls) or len(pulls) != self.sample_size:
            raise ValueError(
                "sample_size differs from the pull requests the report lists"
            )
        if self.sample_size > self.population_count:
            raise ValueError("the sample is larger than the population")
        count = len(self.runs)
        if self.narrowed_share_sample_size != count:
            raise ValueError("narrowed_share_sample_size differs from the listed runs")
        narrowed = sum(run.kind is EnumSelectionKind.NARROWED for run in self.runs)
        _equal(
            "narrowed_share", self.narrowed_share, narrowed / count if count else None
        )
        for name, kind in (
            ("narrowed", EnumSelectionKind.NARROWED),
            ("full", EnumSelectionKind.FULL_SUITE),
        ):
            stated: ModelTimeSavedGroup = getattr(self, name)
            listed = ModelTimeSavedGroup.from_runs(self.runs, kind)
            if (
                stated.sample_size != listed.sample_size
                or stated.run_ids != listed.run_ids
            ):
                raise ValueError(f"{name}: sample size or run ids differ from the runs")
            for figure in (
                "test_seconds_total",
                "test_seconds_per_run",
                "ci_minutes_total",
                "ci_minutes_per_pr",
            ):
                _equal(
                    f"{name}.{figure}",
                    getattr(stated, figure),
                    getattr(listed, figure),
                )
        return self


def _equal(name: str, stated: float | None, listed: float | None) -> None:
    if stated is None or listed is None:
        if stated is not listed:
            raise ValueError(f"{name} differs from the listed runs")
    elif abs(stated - listed) > _TOLERANCE:
        raise ValueError(f"{name} {stated} differs from the listed runs' {listed}")
