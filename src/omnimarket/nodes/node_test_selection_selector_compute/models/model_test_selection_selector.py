# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Wire types of the test-selection selector (OMN-23296)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.nodes.node_test_selection_selector_compute.models.model_file_level_closure import (
    EnumRootConftestEdge,
)


class EnumSelectorOutcome(StrEnum):
    #: The selection runs narrowed, split into ``split_count`` shards.
    NARROWED = "narrowed"
    #: The selection needs more shards than a narrowed run may take: it takes the full-suite matrix.
    FULL_SUITE_TOO_HEAVY = "full_suite_too_heavy"
    #: The recorded durations could not be read, so the weight is unknown: it takes the full-suite matrix.
    FULL_SUITE_DURATIONS_UNREAD = "full_suite_durations_unread"


class ModelSelectorPolicy(BaseModel):
    """Every setting of the selector, read from ``policy.yaml``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Estimated test seconds one shard of a narrowed selection carries; the full suite's own share
    #: (the recorded suite total over ``full_split_count``), held within ``record_tolerance_ratio`` by a test.
    target_shard_seconds: int = Field(ge=1)
    #: Most shards a narrowed selection may take.
    max_narrowed_shards: int = Field(ge=1)
    #: Estimated test seconds above which a selection takes the full suite (the operator's narrowed-run bound).
    narrowed_bound_seconds: int = Field(ge=1)
    #: Seconds a test file with no duration entry costs: the durations file's p90.
    untimed_file_seconds: float = Field(ge=0)
    #: Allowed relative gap between ``target_shard_seconds * full_split_count`` and the recorded suite total,
    #: and between ``untimed_file_seconds`` and the durations file's p90.
    record_tolerance_ratio: float = Field(gt=0, lt=1)
    #: Bounds the policy-bound report prices beside the policy bound.
    comparison_bounds_seconds: tuple[int, ...]
    durations_path: str = Field(min_length=1)
    path_count_shards: tuple[tuple[int, int], ...]
    path_count_max_shards: int = Field(ge=1)
    #: The stage gate: a narrowing rule is active only at or above its stage; 0 is shadow.
    selection_stage: int = Field(ge=0, le=4)
    #: The stage at which the file-level closure replaces the module-level escalations. None only in
    #: a frozen replay snapshot made before the rule existed; ``policy.yaml`` always sets it.
    file_level_closure_stage: int | None = Field(default=None, ge=1, le=4)
    #: Whether a closure that reaches the root tests/conftest.py selects the tree (keep) or runs the
    #: whole-tree collection gate instead (cut). None under the same condition.
    root_conftest_edge: EnumRootConftestEdge | None = None
    #: Shards of the full-suite matrix, which a flag-off run and every escalation take.
    full_split_count: int = Field(ge=1, le=40)
    #: Days a pull request's selection record artifact is kept.
    record_retention_days: int = Field(ge=1, le=90)
    #: Consecutive clean nightly runs a stage receipt covers before the stage may be entered. The default
    #: lets the frozen replay snapshot of the baseline receipt, written before this key existed, still load;
    #: ``policy.yaml`` holds the value the gate reads.
    stage_clean_nights: int = Field(default=7, ge=1, le=30)
    #: Pull request records, over the receipt's nights, that hold an entry for the stage entered (same default rule).
    stage_min_pr_records: int = Field(default=10, ge=1)
    #: Fewest changes the stage 1 comparison must cover. Stage 1 is entered on one passing comparison over the
    #: recorded set; a comparison over fewer changes than this is never a pass. The default lets a frozen replay
    #: snapshot written before this key existed still load; ``policy.yaml`` holds the value the gate reads.
    stage_min_compared_changes: int = Field(default=10, ge=1)
    #: The ``selection_by_stage`` entry the code graph comparison reads as the parse side. Absent in
    #: the frozen replay tree, which predates it.
    graph_compared_stage: int | None = Field(default=None, ge=0, le=4)
    #: Fewest valid comparisons the comparison's verdict part one needs; fewer is ``insufficient``.
    #: Absent in the frozen replay tree, which predates it.
    graph_min_valid_comparisons: int | None = Field(default=None, ge=1)
    #: A night's record is the check run ``<prefix>:<slot date>`` on the tested head commit (same default rule).
    record_check_name_prefix: str = Field(
        default="nightly-attribution", pattern=r"^[a-z0-9][a-z0-9-]*$"
    )
    #: The stage-savings report's first pull request: the one that took the stage live. None only in a frozen
    #: replay snapshot made before the report existed; ``policy.yaml`` always sets it.
    savings_report_first_pr: int | None = Field(default=None, ge=1)
    #: The workflow file whose run carries a pull request's selection record artifact (same default rule).
    savings_report_workflow: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9_.-]+$"
    )
    #: Most pull requests the report lists from the repository gateway in one read (same default rule).
    savings_report_pr_limit: int | None = Field(default=None, ge=1, le=300)
    #: Largest selection record archive the report fetches, in bytes (same default rule).
    savings_report_artifact_max_bytes: int | None = Field(default=None, ge=1, le=524288)
    #: The span report_time_saved covers, in days, and how many pull requests it reads at once.
    time_saved_window_days: int | None = Field(default=None, ge=1)
    time_saved_read_workers: int | None = Field(default=None, ge=1, le=16)

    def time_saved_settings(self) -> tuple[int, int]:
        """The window in days and the reads at once; a policy that sets neither cannot report."""
        if self.time_saved_window_days is None or self.time_saved_read_workers is None:
            raise ValueError("the policy sets no time_saved_* keys")
        return self.time_saved_window_days, self.time_saved_read_workers

    def savings_report_settings(self) -> tuple[int, str, int, int]:
        """The report's first pull request, workflow, list limit and archive cap; a policy that sets none cannot report."""
        if (
            self.savings_report_first_pr is None
            or self.savings_report_workflow is None
            or self.savings_report_pr_limit is None
            or self.savings_report_artifact_max_bytes is None
        ):
            raise ValueError("the policy sets no savings_report_* keys")
        return (
            self.savings_report_first_pr,
            self.savings_report_workflow,
            self.savings_report_pr_limit,
            self.savings_report_artifact_max_bytes,
        )

    def closure_settings(self) -> tuple[int, EnumRootConftestEdge]:
        """The closure's stage and root conftest edge; a policy that sets neither cannot select by closure."""
        if self.file_level_closure_stage is None or self.root_conftest_edge is None:
            raise ValueError(
                "the policy sets no file_level_closure_stage and root_conftest_edge"
            )
        return self.file_level_closure_stage, self.root_conftest_edge

    @model_validator(mode="after")
    def _ladder_is_ordered(self) -> ModelSelectorPolicy:
        if (
            self.narrowed_bound_seconds
            > self.max_narrowed_shards * self.target_shard_seconds
        ):
            raise ValueError(
                "narrowed_bound_seconds may not exceed max_narrowed_shards * target_shard_seconds"
            )
        bounds = [paths for paths, _ in self.path_count_shards]
        if bounds != sorted(set(bounds)):
            raise ValueError("path_count_shards must rise by selected path count")
        if (
            max(
                [shards for _, shards in self.path_count_shards]
                + [self.path_count_max_shards]
            )
            > self.max_narrowed_shards
        ):
            raise ValueError("the path-count rule may not exceed max_narrowed_shards")
        return self


class ModelSelectorRequest(BaseModel):
    """One narrowed selection to size: its test paths and the checkout the durations are read from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    selected_paths: tuple[str, ...] = Field(min_length=1)
    repo_root: str = Field(min_length=1)


class ModelSelectorDecision(BaseModel):
    """The shard count (or the escalation) the selector answers, with the estimate it rests on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumSelectorOutcome
    #: Shards of a narrowed run; None when the selection takes the full-suite matrix.
    split_count: int | None = Field(default=None, ge=1)
    #: Recorded serial seconds the selected paths cover; None when the durations were unread.
    estimated_seconds: float | None = Field(default=None, ge=0)
    #: Estimated seconds one shard carries (estimated_seconds / split_count); None on escalation.
    shard_seconds: float | None = Field(default=None, ge=0)

    @property
    def escalates_to_full_suite(self) -> bool:
        return self.outcome is not EnumSelectorOutcome.NARROWED

    @model_validator(mode="after")
    def _split_count_only_when_narrowed(self) -> ModelSelectorDecision:
        if self.escalates_to_full_suite != (self.split_count is None):
            raise ValueError(
                "split_count is set exactly when the selection is narrowed"
            )
        return self


class ModelSelectorFailed(BaseModel):
    """Published when a request cannot be graded at all (an unreadable payload)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str
    terminal_failure_cause: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _cause_is_the_reason(cls, data: object) -> object:
        """The runtime's failure-terminal guard reads ``terminal_failure_cause``."""
        if isinstance(data, dict) and data.get("terminal_failure_cause") is None:
            return {**data, "terminal_failure_cause": data.get("reason")}
        return data
