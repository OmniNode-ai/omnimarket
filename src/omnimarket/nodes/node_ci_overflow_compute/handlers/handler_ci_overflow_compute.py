# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_ci_overflow_compute: a pure decision, no I/O, no clock, no state."""

from __future__ import annotations

from omnimarket.models.ci_overflow import (
    EnumOverflowMode,
    EnumOverflowRead,
    EnumOverflowReason,
    EnumOverflowSignal,
    ModelOverflowAsk,
    ModelOverflowBacklog,
    ModelOverflowDecision,
    ModelOverflowDecisionRequest,
    ModelOverflowLimits,
    ModelOverflowLoad,
)


class HandlerCiOverflowCompute:
    """Answer one overflow question from the readings and limits in the request."""

    def handle(self, request: ModelOverflowDecisionRequest) -> ModelOverflowDecision:
        return self.decide(request)

    def decide(self, request: ModelOverflowDecisionRequest) -> ModelOverflowDecision:
        return decide(request)


def read_overload(
    load: ModelOverflowLoad, request: ModelOverflowDecisionRequest
) -> EnumOverflowSignal:
    fresh_hosts = set()
    over_hosts = set()
    for entry in load.hosts:
        if entry.host not in request.limits.runner_hosts:
            continue
        if (
            request.now - entry.seen_at
        ).total_seconds() <= request.limits.host_reading_max_age_seconds:
            fresh_hosts.add(entry.host)
            if entry.is_over:
                over_hosts.add(entry.host)
    missing_count = len(set(request.limits.runner_hosts) - fresh_hosts)
    if (
        len(over_hosts) >= request.limits.min_overloaded_hosts
        and load.overtaxed_since is not None
        and (request.now - load.overtaxed_since).total_seconds()
        >= request.limits.overload_hold_seconds
    ):
        return EnumOverflowSignal.OVER
    if (
        missing_count >= 1
        and len(over_hosts) + missing_count >= request.limits.min_overloaded_hosts
    ):
        return EnumOverflowSignal.UNKNOWN
    return EnumOverflowSignal.FREE


def read_held_up(backlog: ModelOverflowBacklog, limit: int) -> EnumOverflowSignal:
    if backlog.read is EnumOverflowRead.FAILED:
        return EnumOverflowSignal.UNKNOWN
    if backlog.held_up_runs is not None and backlog.held_up_runs >= limit:
        return EnumOverflowSignal.OVER
    if backlog.read is EnumOverflowRead.COMPLETE:
        return EnumOverflowSignal.FREE
    return EnumOverflowSignal.UNKNOWN


def refuse_ask(
    ask: ModelOverflowAsk, limits: ModelOverflowLimits
) -> EnumOverflowReason | None:
    if limits.mode == EnumOverflowMode.OFF:
        return EnumOverflowReason.SWITCHED_OFF
    if not any(
        job.repository == ask.repository and job.job_key == ask.job_key
        for job in limits.jobs
    ):
        return EnumOverflowReason.JOB_NOT_APPROVED
    if not ask.is_pull_request or ask.is_draft or not ask.is_same_repository:
        return EnumOverflowReason.TRIGGER_NOT_APPROVED
    return None


def choose_reason(
    overload: EnumOverflowSignal, held_up: EnumOverflowSignal
) -> EnumOverflowReason:
    if overload is EnumOverflowSignal.OVER and held_up is EnumOverflowSignal.OVER:
        return EnumOverflowReason.OVERLOADED_AND_HELD_UP
    if overload is EnumOverflowSignal.OVER:
        return EnumOverflowReason.MACHINES_OVERLOADED
    if held_up is EnumOverflowSignal.OVER:
        return EnumOverflowReason.RUNS_HELD_UP
    if overload is EnumOverflowSignal.FREE and held_up is EnumOverflowSignal.FREE:
        return EnumOverflowReason.RUNNERS_FREE
    return EnumOverflowReason.READING_UNKNOWN


def highest_day_cost(runs_today: int, limits: ModelOverflowLimits) -> int:
    """The most the day can cost with the asked run: each run at its longest, at the price of a started minute."""
    return (
        (runs_today + 1)
        * limits.workflow.outside_limit_minutes
        * limits.price_micro_usd_per_minute
    )


def runs_the_money_allows(limits: ModelOverflowLimits) -> int | None:
    """How many longest runs the day's money allows, or None when a run costs nothing."""
    cost = limits.workflow.outside_limit_minutes * limits.price_micro_usd_per_minute
    if cost <= 0:
        return None
    return limits.cost_micro_usd_per_day // cost


def decide(request: ModelOverflowDecisionRequest) -> ModelOverflowDecision:
    overload = read_overload(request.load, request)
    held_up = read_held_up(request.backlog, request.limits.held_up_runs)
    refused = refuse_ask(request.ask, request.limits)
    if refused is not None:
        return ModelOverflowDecision(
            ask_id=request.ask.ask_id,
            goes=False,
            reason=refused,
            job=None,
            overload=overload,
            held_up=held_up,
            day_limit=request.limits.outside_runs_per_day,
            overtaxed_since=request.load.overtaxed_since,
        )
    reason = choose_reason(overload, held_up)
    if reason not in (
        EnumOverflowReason.MACHINES_OVERLOADED,
        EnumOverflowReason.RUNS_HELD_UP,
        EnumOverflowReason.OVERLOADED_AND_HELD_UP,
    ):
        return ModelOverflowDecision(
            ask_id=request.ask.ask_id,
            goes=False,
            reason=reason,
            job=None,
            overload=overload,
            held_up=held_up,
            day_limit=request.limits.outside_runs_per_day,
            overtaxed_since=request.load.overtaxed_since,
        )
    if request.runs_today >= request.limits.outside_runs_per_day:
        return ModelOverflowDecision(
            ask_id=request.ask.ask_id,
            goes=False,
            reason=EnumOverflowReason.DAY_LIMIT,
            job=None,
            overload=overload,
            held_up=held_up,
            day_limit=request.limits.outside_runs_per_day,
            overtaxed_since=request.load.overtaxed_since,
        )
    day_cost = highest_day_cost(request.runs_today, request.limits)
    if day_cost > request.limits.cost_micro_usd_per_day:
        return ModelOverflowDecision(
            ask_id=request.ask.ask_id,
            goes=False,
            reason=EnumOverflowReason.DAY_COST,
            job=None,
            overload=overload,
            held_up=held_up,
            day_limit=request.limits.outside_runs_per_day,
            overtaxed_since=request.load.overtaxed_since,
            day_cost_micro_usd=day_cost,
            day_cost_limit_micro_usd=request.limits.cost_micro_usd_per_day,
        )
    if request.limits.mode == EnumOverflowMode.SHADOW:
        return ModelOverflowDecision(
            ask_id=request.ask.ask_id,
            goes=False,
            reason=EnumOverflowReason.SHADOW_ONLY,
            job=None,
            overload=overload,
            held_up=held_up,
            day_limit=request.limits.outside_runs_per_day,
            overtaxed_since=request.load.overtaxed_since,
        )
    job = None
    for candidate in request.limits.jobs:
        if (
            candidate.repository == request.ask.repository
            and candidate.job_key == request.ask.job_key
        ):
            job = candidate
            break
    return ModelOverflowDecision(
        ask_id=request.ask.ask_id,
        goes=True,
        reason=reason,
        job=job,
        overload=overload,
        held_up=held_up,
        day_limit=request.limits.outside_runs_per_day,
        overtaxed_since=request.load.overtaxed_since,
        cost_allows_runs=runs_the_money_allows(request.limits),
    )


__all__ = ["HandlerCiOverflowCompute"]
