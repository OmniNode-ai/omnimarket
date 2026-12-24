# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The wait a client owes the gateway after a 429 (OMN-18222, OMN-27696).

The status poll and the receipt fetch of the tenant delegation client both meet
the gateway's rate limit, and both wait it out the same way: the server's
``Retry-After`` if it sent one, a doubling jittered backoff if it did not.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

import httpx
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError

# How the wait grows after a 429 that carried no ``Retry-After``. Doubling,
# capped below the gateway's own 60 s window: waiting longer than the window
# that is refusing you buys nothing, because the window has already rolled.
THROTTLE_BACKOFF_FACTOR: Final[float] = 2.0
THROTTLE_MAX_WAIT_SECONDS: Final[float] = 30.0

# How long a receipt fetch keeps waiting out a 429: one gateway rate window.
DEFAULT_RECEIPT_BUDGET_SECONDS: Final[float] = 60.0

# Full-jitter band. Two clients throttled by the same window must not come back
# in lockstep and refuse each other again.
JITTER_FLOOR: Final[float] = 0.5


class CloudDelegationThrottledError(ModelOnexError):
    """The gateway answered 429: back-pressure, not a verdict on the workflow.

    A subclass rather than a new error family, so every caller that already
    handles ``ModelOnexError`` with ``QUOTA_EXCEEDED`` is unchanged; only the
    loops that wait a 429 out look for the subclass.

    ``retry_after_seconds`` is the server's own instruction when it sent one.
    It is ``None`` when the header was absent or not a number of seconds -- the
    gateway's RPM middleware sends no such header today, which is exactly why
    the client must own a backoff of its own rather than depending on one.
    """

    def __init__(self, message: str, *, retry_after_seconds: float | None) -> None:
        super().__init__(message, error_code=EnumCoreErrorCode.QUOTA_EXCEEDED)
        self.retry_after_seconds = retry_after_seconds


def next_throttle_base(
    *, previous: float | None, floor: float, minimum: float
) -> float:
    """Grow the throttle wait, starting from the caller's own cadence.

    Starting at the cadence rather than at a constant keeps a caller who
    deliberately waits longer from being backed off to something faster than
    they asked for; ``minimum`` is the cadence no caller is backed off below.
    """
    if previous is None:
        return min(max(floor, minimum), THROTTLE_MAX_WAIT_SECONDS)
    return min(previous * THROTTLE_BACKOFF_FACTOR, THROTTLE_MAX_WAIT_SECONDS)


def throttle_wait(
    *,
    retry_after_seconds: float | None,
    base: float,
    jitter_fn: Callable[[], float],
) -> float:
    """The server's instruction if it gave one, a jittered backoff if not.

    ``Retry-After`` is obeyed as sent, with no jitter: it is an instruction
    about one window, not a guess, and spreading it would mean coming back
    before the server said to.
    """
    if retry_after_seconds is not None:
        return retry_after_seconds
    return base * (JITTER_FLOOR + (1.0 - JITTER_FLOOR) * jitter_fn())


def next_throttle_pause(
    *,
    previous: float | None,
    retry_after_seconds: float | None,
    floor: float,
    minimum: float,
    jitter_fn: Callable[[], float],
) -> tuple[float, float]:
    """The grown backoff base and the wait to sleep for one more 429."""
    base = next_throttle_base(previous=previous, floor=floor, minimum=minimum)
    wait = throttle_wait(
        retry_after_seconds=retry_after_seconds, base=base, jitter_fn=jitter_fn
    )
    return base, wait


def wait_out_throttle(
    send: Callable[[], httpx.Response],
    accept: Callable[[httpx.Response], None],
    *,
    budget_seconds: float,
    interval_seconds: float,
    clears_by_waiting: Callable[[httpx.Response], bool],
    spent: Callable[[str, int, float], str],
    sleep_fn: Callable[[float], None],
    monotonic_fn: Callable[[], float],
    jitter_fn: Callable[[], float],
) -> tuple[httpx.Response, float]:
    """Send until ``accept`` takes the answer, waiting out a 429 within a budget.

    Returns the accepted response and the seconds spent on refusals (0 when
    there were none). A refusal ``clears_by_waiting`` rejects is raised as it
    came; a spent budget raises with the message ``spent`` builds from the last
    refusal, the number of refusals and the seconds waited.
    """
    started_at = monotonic_fn()
    base: float | None = None
    refused = 0
    while True:
        response = send()
        try:
            accept(response)
        except CloudDelegationThrottledError as throttled:
            if not clears_by_waiting(response):
                raise
            refused += 1
            waited = monotonic_fn() - started_at
            if waited >= budget_seconds:
                raise CloudDelegationThrottledError(
                    spent(throttled.message, refused, waited),
                    retry_after_seconds=throttled.retry_after_seconds,
                ) from throttled
            base, wait = next_throttle_pause(
                previous=base,
                retry_after_seconds=throttled.retry_after_seconds,
                floor=interval_seconds,
                minimum=interval_seconds,
                jitter_fn=jitter_fn,
            )
            sleep_fn(min(wait, budget_seconds - waited))
            continue
        return response, monotonic_fn() - started_at if refused else 0.0


def poll_throttle_note(throttled_polls: int) -> str:
    """The sentence a spent poll budget adds when the gateway refused polls."""
    if throttled_polls <= 0:
        return ""
    return (
        f" {throttled_polls} poll(s) were refused by the gateway's rate "
        f"limit and waited out, which is back-pressure on the polling, not "
        f"a failure of the delegation."
    )


def receipt_refusal(message: str, refused: int, budget_seconds: float) -> str:
    """The throttled message plus how many receipt reads were refused (OMN-27740).

    Every refusal but the last was waited out; the last is the one that found
    no budget left to wait in.
    """
    return (
        f"{message} After the delegation finished, {refused} receipt reads "
        f"were refused and {refused - 1} waited out within the "
        f"{budget_seconds:g}s left of its budget."
    )


def submit_refusal(message: str, waited_seconds: float) -> str:
    """The throttled message once a submit's wait budget is spent (OMN-27346)."""
    return (
        f"{message} This was the gateway's per-minute request limit: the client "
        f"waited {waited_seconds:g}s and the delegation was never accepted. Send "
        f"it again once the minute has passed."
    )


def poll_budget_note(
    deadline_seconds: float,
    deadline_source: str | None,
    observed: str,
    workflow_id: str,
) -> str:
    """Whose budget a spent poll was: the caller's, or the platform's own bound.

    A budget the caller chose and the platform's declared bound are different
    facts about the same elapsed time, and the customer's next move differs:
    the first says wait longer, the second says the runtime owed a terminal.
    """
    if deadline_source:
        return (
            f" The {deadline_seconds:g}s budget is {deadline_source}, so a "
            f"workflow still '{observed}' here should already have been closed "
            f"out by the runtime; report it if it stays non-terminal."
        )
    return (
        f" Retrieve it later with 'onex cloud receipt {workflow_id}' "
        f"— it has NOT failed, it has not finished yet."
    )


def poll_failure_note(
    workflow_id: str,
    failure: str,
    *,
    elapsed_seconds: float,
    deadline_seconds: float,
    deadline_source: str | None,
    observed: str,
) -> str:
    """The message for a status poll that failed inside a bounded wait (OMN-18296)."""
    source = f", {deadline_source}" if deadline_source else ""
    return (
        f"delegation {workflow_id}: a status poll failed {elapsed_seconds:g}s "
        f"into the {deadline_seconds:g}s bound{source}. The workflow was last "
        f"seen '{observed}'. Failure: {failure} Retrieve it later with "
        f"'onex cloud receipt {workflow_id}'."
    )


def receipt_budget(
    explicit: float | None, poll_deadline_at: float | None, now: float
) -> float:
    """The receipt read's wait budget (OMN-27740).

    An explicit budget wins; otherwise what the status poll left of its own
    deadline; otherwise one gateway rate window.
    """
    if explicit is not None:
        return explicit
    if poll_deadline_at is None:
        return DEFAULT_RECEIPT_BUDGET_SECONDS
    return max(0.0, poll_deadline_at - now)
