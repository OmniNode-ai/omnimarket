# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_lab_unit_wait."""

from __future__ import annotations

from omnimarket.models.model_lab_unit_wait import (
    EnumLabUnitWaitStep,
    ModelLabUnitReading,
    ModelLabUnitWaitVerdict,
    ModelNodeLabUnitWaitRequest,
    ModelNodeLabUnitWaitResult,
)


class HandlerNodeLabUnitWait:
    """Handler of the node."""

    def handle(
        self,
        request: ModelNodeLabUnitWaitRequest,
    ) -> ModelNodeLabUnitWaitResult:
        effective_wait_value = effective_wait(
            wait_asked=request.wait_asked,
            ceiling=request.ceiling,
        )
        newer_reading_value = newer_reading(
            seen=request.seen,
            heard=request.heard,
        )
        next_step_value = next_step(
            wait_asked=request.wait_asked,
            dry_run=request.dry_run,
            placed=request.placed,
            refusal=request.refusal,
            ceiling_read=request.ceiling_read,
            effective_wait=effective_wait_value,
            previous_deadline=request.previous_deadline,
            now=request.now,
            newer_reading=newer_reading_value,
        )
        return ModelNodeLabUnitWaitResult(
            next_step=next_step_value,
        )


def effective_wait(
    wait_asked: int | None,
    ceiling: int | None,
) -> int | None:
    """Seconds the caller may wait. None, meaning no waiting, when wait_asked is None or not above zero, or ceiling is None or not above zero. Otherwise the smaller of wait_asked and ceiling."""
    if wait_asked is None or wait_asked <= 0 or ceiling is None or ceiling <= 0:
        return None
    return min(wait_asked, ceiling)


def newer_reading(
    seen: tuple[ModelLabUnitReading, ...],
    heard: tuple[ModelLabUnitReading, ...],
) -> bool:
    """True when some reading in heard is of a host with no reading in seen, or has an advertised_at later than every reading of the same host in seen. A reading equal to or older than one in seen does not count. False when heard is empty."""
    for reading in heard:
        latest_seen = None
        for prior in seen:
            if prior.host_name == reading.host_name and (
                latest_seen is None or prior.advertised_at > latest_seen
            ):
                latest_seen = prior.advertised_at
        if latest_seen is None or reading.advertised_at > latest_seen:
            return True
    return False


def next_step(
    wait_asked: int | None,
    dry_run: bool,
    placed: bool,
    refusal: str,
    ceiling_read: bool,
    effective_wait: int | None,
    previous_deadline: float | None,
    now: float,
    newer_reading: bool,
) -> ModelLabUnitWaitVerdict:
    """The next step, decided in this order: give up when a deadline exists and now has reached it; proceed when placed; end when wait_asked is None, or dry_run, or refusal is not over_capacity; read_ceiling when ceiling_read is False; not_waiting when effective_wait is None; ask_again when previous_deadline exists and newer_reading; otherwise keep_waiting. The verdict's deadline is previous_deadline whenever one exists, unchanged; when none exists it is now plus effective_wait only for a keep_waiting step, else None. capped is True only when this verdict sets the deadline and effective_wait is below wait_asked."""
    if previous_deadline is not None and now >= previous_deadline:
        step = EnumLabUnitWaitStep.GIVE_UP
    elif placed:
        step = EnumLabUnitWaitStep.PROCEED
    elif wait_asked is None or dry_run or refusal != "over_capacity":
        step = EnumLabUnitWaitStep.END
    elif not ceiling_read:
        step = EnumLabUnitWaitStep.READ_CEILING
    elif effective_wait is None:
        step = EnumLabUnitWaitStep.NOT_WAITING
    elif previous_deadline is not None and newer_reading:
        step = EnumLabUnitWaitStep.ASK_AGAIN
    else:
        step = EnumLabUnitWaitStep.KEEP_WAITING

    if previous_deadline is not None:
        return ModelLabUnitWaitVerdict(
            step=step, deadline=previous_deadline, capped=False
        )
    if (
        step is EnumLabUnitWaitStep.KEEP_WAITING
        and effective_wait is not None
        and wait_asked is not None
    ):
        return ModelLabUnitWaitVerdict(
            step=step,
            deadline=now + effective_wait,
            capped=effective_wait < wait_asked,
        )
    return ModelLabUnitWaitVerdict(step=step, deadline=None, capped=False)
