# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_lab_unit_wait."""

from __future__ import annotations

from pydantic import JsonValue

from omnimarket.models.model_lab_unit_wait import (
    EnumLabUnitCeilingSource,
    EnumLabUnitWaitExit,
    EnumLabUnitWaitMark,
    EnumLabUnitWaitSay,
    EnumLabUnitWaitStep,
    ModelLabUnitEffectiveWait,
    ModelLabUnitHostReason,
    ModelLabUnitReading,
    ModelLabUnitWaitAnswer,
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
            ceiling_source=request.ceiling_source,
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
            effective_wait=effective_wait_value.seconds,
            previous_deadline=request.previous_deadline,
            now=request.now,
            newer_reading=newer_reading_value,
        )
        wait_seconds_value = wait_seconds(
            next_step=next_step_value,
            now=request.now,
        )
        seen_after_value = seen_after(
            next_step=next_step_value,
            previous_deadline=request.previous_deadline,
            seen=request.seen,
            heard=request.heard,
        )
        reasons_value = reasons(
            host_reasons=request.host_reasons,
            need_tools=request.need_tools,
        )
        told_reason_value = told_reason(
            placed=request.placed,
            reasons=reasons_value,
            held_reason=request.held_reason,
        )
        waited_seconds_value = waited_seconds(
            effective_wait=effective_wait_value.seconds,
            previous_deadline=request.previous_deadline,
            now=request.now,
        )
        said_value = said(
            next_step=next_step_value,
            previous_deadline=request.previous_deadline,
            mark=effective_wait_value.mark,
        )
        answer_value = answer(
            next_step=next_step_value,
            wait_seconds=wait_seconds_value,
            seen_after=seen_after_value,
            told_reason=told_reason_value,
            waited_seconds=waited_seconds_value,
            said=said_value,
        )
        exit_word_value = exit_word(
            next_step=next_step_value,
            refusal=request.refusal,
            hosts_unjudged=request.hosts_unjudged,
        )
        return ModelNodeLabUnitWaitResult(
            answer=answer_value,
            exit_word=exit_word_value,
        )


def effective_wait(
    wait_asked: int | None,
    ceiling: JsonValue,
    ceiling_source: EnumLabUnitCeilingSource,
) -> ModelLabUnitEffectiveWait:
    """Return no seconds and exactly one mark for these cases in order. If wait_asked is None or nonpositive, NOT_ASKED regardless of the ceiling. If ceiling_source is ABSENT or UNREAD, the matching mark. For a VALUE, only a positive integer is usable. A boolean, float (even integral), string, null, array, object or nonpositive integer gives UNUSABLE. For a usable ceiling return the smaller of wait_asked and ceiling in seconds and no mark."""
    if wait_asked is None or wait_asked <= 0:
        return ModelLabUnitEffectiveWait(
            seconds=None, mark=EnumLabUnitWaitMark.NOT_ASKED
        )
    if ceiling_source is EnumLabUnitCeilingSource.ABSENT:
        return ModelLabUnitEffectiveWait(seconds=None, mark=EnumLabUnitWaitMark.ABSENT)
    if ceiling_source is EnumLabUnitCeilingSource.UNREAD:
        return ModelLabUnitEffectiveWait(seconds=None, mark=EnumLabUnitWaitMark.UNREAD)
    if type(ceiling) is not int or ceiling <= 0:
        return ModelLabUnitEffectiveWait(
            seconds=None, mark=EnumLabUnitWaitMark.UNUSABLE
        )
    return ModelLabUnitEffectiveWait(seconds=min(wait_asked, ceiling), mark=None)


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
    """The next step, decided in this order: give_up when a deadline exists and now has reached it; when dry_run, shown if placed, else end; send when placed; end when wait_asked is None, or refusal is not over_capacity; read_ceiling when ceiling_read is False; not_waiting when effective_wait is None; ask_again when previous_deadline exists and newer_reading; otherwise keep_waiting. The verdict's deadline is previous_deadline whenever one exists, unchanged; when none exists it is now plus effective_wait only for a keep_waiting step, else None. capped is True only when this verdict sets the deadline and effective_wait is below wait_asked."""
    if previous_deadline is not None and now >= previous_deadline:
        step = EnumLabUnitWaitStep.GIVE_UP
    elif dry_run:
        step = EnumLabUnitWaitStep.SHOWN if placed else EnumLabUnitWaitStep.END
    elif placed:
        step = EnumLabUnitWaitStep.SEND
    elif wait_asked is None or refusal != "over_capacity":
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
        deadline = previous_deadline
        capped = False
    elif step is EnumLabUnitWaitStep.KEEP_WAITING and effective_wait is not None:
        deadline = now + effective_wait
        capped = wait_asked is not None and effective_wait < wait_asked
    else:
        deadline = None
        capped = False
    return ModelLabUnitWaitVerdict(step=step, deadline=deadline, capped=capped)


def wait_seconds(
    next_step: ModelLabUnitWaitVerdict,
    now: float,
) -> float:
    """Seconds to wait before looking again. The verdict's deadline minus now when the verdict's step is keep_waiting and it has a deadline, never below 0.0. Otherwise 0.0."""
    if (
        next_step.step is EnumLabUnitWaitStep.KEEP_WAITING
        and next_step.deadline is not None
    ):
        return max(0.0, next_step.deadline - now)
    return 0.0


def seen_after(
    next_step: ModelLabUnitWaitVerdict,
    previous_deadline: float | None,
    seen: tuple[ModelLabUnitReading, ...],
    heard: tuple[ModelLabUnitReading, ...],
) -> tuple[ModelLabUnitReading, ...]:
    """The readings to hold as seen from now on: heard when previous_deadline is None or the verdict's step is ask_again, otherwise seen, unchanged."""
    if previous_deadline is None or next_step.step is EnumLabUnitWaitStep.ASK_AGAIN:
        return heard
    return seen


def reasons(
    host_reasons: tuple[ModelLabUnitHostReason, ...],
    need_tools: tuple[str, ...],
) -> str:
    """What each host last said, as it is shown. For each entry of host_reasons, in order, the text is the entry's host_name, then ': ', then the entry's reason in which, for each word of need_tools in order, every occurrence of repr(word) is replaced by the text '<needed>' with its single quotes. The host_name is never changed. The entries are joined with '; '. The empty string when host_reasons is empty."""
    parts: list[str] = []
    for entry in host_reasons:
        reason = entry.reason
        for word in need_tools:
            reason = reason.replace(repr(word), "'<needed>'")
        parts.append(entry.host_name + ": " + reason)
    return "; ".join(parts)


def told_reason(
    placed: bool,
    reasons: str,
    held_reason: str,
) -> str:
    """The last refusal, the reason that is told and held: held_reason when placed, otherwise reasons."""
    if placed:
        return held_reason
    return reasons


def waited_seconds(
    effective_wait: int | None,
    previous_deadline: float | None,
    now: float,
) -> float:
    """Seconds waited. 0.0 when previous_deadline or effective_wait is None. Otherwise now minus the start of the wait, where the start is previous_deadline minus effective_wait."""
    if previous_deadline is None or effective_wait is None:
        return 0.0
    return now - (previous_deadline - effective_wait)


def said(
    next_step: ModelLabUnitWaitVerdict,
    previous_deadline: float | None,
    mark: EnumLabUnitWaitMark | None,
) -> tuple[EnumLabUnitWaitSay, ...]:
    """What is told now, in this order, each only when its condition holds: asking_again when previous_deadline is None and the verdict has a deadline; capped when the verdict's capped is True; only for the not_waiting step, tell one word from the mark alone (ABSENT gives CEILING_ABSENT, UNREAD gives CEILING_UNREAD, UNUSABLE gives CEILING_NOT_USABLE, NOT_ASKED gives NOT_ASKED, None gives no word); waited when the step is give_up; placement when previous_deadline is not None and the step is send or end."""
    result: list[EnumLabUnitWaitSay] = []
    if previous_deadline is None and next_step.deadline is not None:
        result.append(EnumLabUnitWaitSay.ASKING_AGAIN)
    if next_step.capped:
        result.append(EnumLabUnitWaitSay.CAPPED)
    if next_step.step is EnumLabUnitWaitStep.NOT_WAITING:
        if mark is EnumLabUnitWaitMark.ABSENT:
            result.append(EnumLabUnitWaitSay.CEILING_ABSENT)
        elif mark is EnumLabUnitWaitMark.UNREAD:
            result.append(EnumLabUnitWaitSay.CEILING_UNREAD)
        elif mark is EnumLabUnitWaitMark.UNUSABLE:
            result.append(EnumLabUnitWaitSay.CEILING_NOT_USABLE)
        elif mark is EnumLabUnitWaitMark.NOT_ASKED:
            result.append(EnumLabUnitWaitSay.NOT_ASKED)
    if next_step.step is EnumLabUnitWaitStep.GIVE_UP:
        result.append(EnumLabUnitWaitSay.WAITED)
    if previous_deadline is not None and next_step.step in (
        EnumLabUnitWaitStep.SEND,
        EnumLabUnitWaitStep.END,
    ):
        result.append(EnumLabUnitWaitSay.PLACEMENT)
    return tuple(result)


def answer(
    next_step: ModelLabUnitWaitVerdict,
    wait_seconds: float,
    seen_after: tuple[ModelLabUnitReading, ...],
    told_reason: str,
    waited_seconds: float,
    said: tuple[EnumLabUnitWaitSay, ...],
) -> ModelLabUnitWaitAnswer:
    """The answer built from the parameters: step and deadline are the verdict's; wait_seconds, told_reason, waited_seconds and said are the parameters of the same name; seen is seen_after. ends is True when the step is send, shown, end, not_waiting or give_up, else False."""
    return ModelLabUnitWaitAnswer(
        step=next_step.step,
        ends=next_step.step
        in {
            EnumLabUnitWaitStep.SEND,
            EnumLabUnitWaitStep.SHOWN,
            EnumLabUnitWaitStep.END,
            EnumLabUnitWaitStep.NOT_WAITING,
            EnumLabUnitWaitStep.GIVE_UP,
        },
        deadline=next_step.deadline,
        wait_seconds=wait_seconds,
        seen=seen_after,
        told_reason=told_reason,
        waited_seconds=waited_seconds,
        said=said,
    )


def exit_word(
    next_step: ModelLabUnitWaitVerdict,
    refusal: str,
    hosts_unjudged: bool,
) -> EnumLabUnitWaitExit:
    """Which way the command ends when the unit is not sent, one word of the closed list, decided in this order: shown when the verdict's step is shown; gave_up when the verdict's step is give_up, whatever the last placement was; nothing_judged when the last placement was refused (refusal is not the empty string) and no host could be judged (hosts_unjudged); otherwise refused."""
    if next_step.step is EnumLabUnitWaitStep.SHOWN:
        return EnumLabUnitWaitExit.SHOWN
    if next_step.step is EnumLabUnitWaitStep.GIVE_UP:
        return EnumLabUnitWaitExit.GAVE_UP
    if refusal != "" and hosts_unjudged:
        return EnumLabUnitWaitExit.NOTHING_JUDGED
    return EnumLabUnitWaitExit.REFUSED
