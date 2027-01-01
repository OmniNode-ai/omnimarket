# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Scope checks and statuses to the same audited base and the same commit."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from omnimarket.models.model_github_gateway_io import (
    ModelCheckRun,
    ModelCommitCheckRunsResult,
    ModelCommitStatusesResult,
)
from omnimarket.models.model_required_contexts_query import (
    ModelRequiredContextsAnswer,
)
from omnimarket.models.pr_head_check.enum_check_run_conclusion import (
    CHECK_RUN_PASSING_CONCLUSIONS,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_delivery_parts import (
    ModelRequiredRollupRequest,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_required_rollup import (
    ModelRequiredRollup,
    RequiredListUnreadError,
)


class HandlerRequiredRollup:
    """Judge the required names of one head."""

    def handle(self, request: ModelRequiredRollupRequest) -> ModelRequiredRollup:
        return self.required_rollup(**dict(request))

    @staticmethod
    def _latest[T](values: list[T], stamp: Callable[[T], str | None]) -> T:
        if len(values) == 1:
            return values[0]
        try:
            times = [datetime.fromisoformat(stamp(item) or "") for item in values]
        except ValueError as exc:
            raise RequiredListUnreadError("check_order_unread") from exc
        if any(ts.utcoffset() is None for ts in times) or times.count(max(times)) != 1:
            raise RequiredListUnreadError("check_order_ambiguous")
        return values[times.index(max(times))]

    @staticmethod
    def latest_named_run(values: list[ModelCheckRun]) -> ModelCheckRun:
        if not values or len({run.app_slug for run in values}) != 1:
            raise RequiredListUnreadError("ambiguous_or_missing_check")
        return HandlerRequiredRollup._latest(values, lambda run: run.started_at)

    @staticmethod
    def _result(
        name: str,
        checks: ModelCommitCheckRunsResult,
        statuses: ModelCommitStatusesResult,
    ) -> str:
        runs = [row for row in checks.check_runs if row.name == name]
        states = [row for row in statuses.statuses if row.context == name]
        if runs and states:
            raise RequiredListUnreadError("ambiguous_check_source")
        if states:
            state = HandlerRequiredRollup._latest(
                states, lambda row: row.created_at
            ).state
            if state not in {"success", "failure", "error", "pending"}:
                raise RequiredListUnreadError("unknown_commit_status")
            return "failure" if state == "error" else state
        if not runs:
            return "pending"
        run = HandlerRequiredRollup.latest_named_run(runs)
        if run.status != "completed":
            return "pending"
        if not run.conclusion:
            raise RequiredListUnreadError("no_check_conclusion")
        return (
            "success" if run.conclusion in CHECK_RUN_PASSING_CONCLUSIONS else "failure"
        )

    @staticmethod
    def _read_time(raw: str | None) -> datetime:
        try:
            value = datetime.fromisoformat(raw or "")
        except ValueError as exc:
            raise RequiredListUnreadError("check_time_unread") from exc
        if value.utcoffset() is None:
            raise RequiredListUnreadError("check_time_unread")
        return value

    @staticmethod
    def _check_observation(
        ci_read_at: str,
        now: datetime,
        names: tuple[str, ...],
        checks: ModelCommitCheckRunsResult,
        statuses: ModelCommitStatusesResult,
    ) -> None:
        """Age belongs to the page. This checks ordering within the same head."""
        observed = HandlerRequiredRollup._read_time(ci_read_at)
        if observed > now:
            raise RequiredListUnreadError("check_time_in_future")
        for run in checks.check_runs:
            if run.name not in names:
                continue
            if (
                run.started_at is not None
                and HandlerRequiredRollup._read_time(run.started_at) > observed
            ):
                raise RequiredListUnreadError("check_read_precedes_run")
            if (
                run.completed_at is not None
                and HandlerRequiredRollup._read_time(run.completed_at) > observed
            ):
                raise RequiredListUnreadError("check_read_precedes_run")
            if run.started_at is None and run.completed_at is None:
                raise RequiredListUnreadError("check_time_unread")
        for status in statuses.statuses:
            if (
                status.context in names
                and HandlerRequiredRollup._read_time(status.created_at) > observed
            ):
                raise RequiredListUnreadError("check_read_precedes_status")

    @staticmethod
    def required_rollup(
        *,
        repo: str,
        number: int,
        base: str,
        head: str,
        required: ModelRequiredContextsAnswer,
        checks: ModelCommitCheckRunsResult,
        statuses: ModelCommitStatusesResult,
        now: datetime,
        ci_read_at: str,
        required_names_max_age: timedelta,
    ) -> ModelRequiredRollup:
        """A required name without a result is pending. Optional failures have no vote."""
        if (
            not isinstance(required, ModelRequiredContextsAnswer)
            or (required.repo, required.branch) != (repo, base)
            or not required.contexts
            or any(not name.strip() for name in required.contexts)
            or len(set(required.contexts)) != len(required.contexts)
        ):
            raise RequiredListUnreadError("required_list_unread")
        if (
            required.audited_at.utcoffset() is None
            or now.utcoffset() is None
            or not isinstance(required_names_max_age, timedelta)
            or required_names_max_age <= timedelta()
            or not timedelta() <= now - required.audited_at <= required_names_max_age
        ):
            raise RequiredListUnreadError("required_list_stale")
        if (
            not isinstance(checks, ModelCommitCheckRunsResult)
            or not isinstance(statuses, ModelCommitStatusesResult)
            or checks.check_name is not None
            or any(
                p.repo != repo or p.head_sha != head or p.truncated
                for p in (checks, statuses)
            )
        ):
            raise RequiredListUnreadError("required_results_incomplete")
        HandlerRequiredRollup._check_observation(
            ci_read_at, now, required.contexts, checks, statuses
        )
        answers = {
            name: HandlerRequiredRollup._result(name, checks, statuses)
            for name in required.contexts
        }
        red = sorted(name for name, v in answers.items() if v == "failure")
        pending = sum(v == "pending" for v in answers.values())
        return ModelRequiredRollup(
            required_names=required.contexts,
            pending_names=tuple(
                name for name, value in answers.items() if value == "pending"
            ),
            repo=repo,
            pr_number=number,
            overall="red" if red else "pending" if pending else "green",
            passed=sum(v == "success" for v in answers.values()),
            failed=len(red),
            pending=pending,
            total=len(answers),
            failing_contexts=red,
        )
