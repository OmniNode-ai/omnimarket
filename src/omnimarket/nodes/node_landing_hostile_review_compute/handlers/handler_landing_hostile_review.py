# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a spent Hostile Reviewer red gets in the landing tick (OMN-20910).

A hostile-review red whose one rerun at a head is spent is red with its verdict, never pending (OMN-19998). The
verdict is read from the Hostile Reviewer job's log:

* ``blocked`` (a finding both voters agree on) is the pull request's own red: a fix worker.
* ``degraded_quorum`` (a voter returned no vote, or the reviewer could not run) is reviewer availability, never code.
  It gets a fresh
  reviewer run while a reviewer slot is free (``FRESH_RERUNS`` per head); with no slot free it waits ``WAIT_MINUTES``
  and is then escalated; a head that spent its fresh runs is escalated and rerun once more every ``RETRY_MINUTES``
  while a slot is free. An escalation is a named gate and one ledger MSG per head to the orchestrator; it sends no
  worker and holds no pull request.
* No verdict (the log was unread or named none) gets one fresh run, then a worker, which reads the log.
"""

from __future__ import annotations

from datetime import datetime

from omnimarket.nodes.node_landing_hostile_review_compute.models.model_landing_hostile_review import (
    ModelLandingHostileReviewRequest,
    ModelLandingHostileReviewResult,
)

FRESH_RERUNS = 3
WAIT_MINUTES = 15
RETRY_MINUTES = 30
MEMO = (
    "rerun_reviewer"  # the controller's per-head step memo for one fresh reviewer run
)

MESSAGE = (
    "{now} | MSG | from=landing-controller | id={now}-landing-controller-{slug} | to={to} | ticket=OMN-20910 | pr={pr} | "
    "head={head} | kind=reviewer | the Hostile Reviewer could not give a verdict on {pr} at head {short_head}: {verdict}, "
    "with reviewer runs in flight {in_flight} of {slots} slots. This is reviewer availability, not code: no fix worker "
    "is sent, and the controller reruns the reviewer when a slot is free"
)


def gate_of(step: str, verdict: str | None, head: str) -> str:
    """The worker gate of a head that waits for a slot or is escalated (named in the tick line)."""
    name = {
        "wait": "hostile_fresh_wait",
        "escalate": "hostile_reviewer_unavailable",
    }.get(step)
    return f"{name}:{verdict or 'unread'}@{head[:12]}" if name else ""


def message(
    now: str,
    to: str,
    pr: str,
    head: str,
    verdict: str | None,
    in_flight: int,
    slots: int,
) -> str:
    """The ledger MSG that reports an escalated head to the orchestrator."""
    return MESSAGE.format(
        now=now,
        to=to,
        pr=pr,
        head=head,
        short_head=head[:12],
        verdict=verdict or "unread",
        in_flight=in_flight,
        slots=slots,
        slug=pr.rpartition("/")[2].replace("#", "-"),
    )


def _minutes_between(earlier: str | None, later: str) -> float | None:
    try:
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        return (
            datetime.strptime(later, fmt) - datetime.strptime(earlier or "", fmt)
        ).total_seconds() / 60
    except ValueError:
        return None


class HandlerLandingHostileReview:
    def handle(
        self, request: ModelLandingHostileReviewRequest
    ) -> ModelLandingHostileReviewResult:
        r = request
        same = r.memory.get("job") == r.job
        since = str(r.memory["since"]) if same and r.memory.get("since") else r.now
        step = self._step(r, since)
        report = step == "escalate" and r.memory.get("reported_head") != r.head
        return ModelLandingHostileReviewResult(
            step=step,
            gate=gate_of(step, r.verdict, r.head),
            report=report,
            memory={
                "job": r.job,
                "since": since,
                "reported_head": r.head if report else r.memory.get("reported_head"),
            },
        )

    @staticmethod
    def _step(r: ModelLandingHostileReviewRequest, since: str) -> str:
        if r.verdict == "blocked":
            return "worker"
        fresh_runs = list((r.stale.get("heads") or {}).get(r.head) or ()).count(MEMO)
        if r.verdict is None and fresh_runs:
            return "worker"
        if fresh_runs >= FRESH_RERUNS:
            idle = _minutes_between(r.stale.get("at"), r.now)
            return (
                "fresh"
                if r.slot_free and idle is not None and idle >= RETRY_MINUTES
                else "escalate"
            )
        if r.slot_free:
            return "fresh"
        waited = _minutes_between(since, r.now)
        return "escalate" if waited is not None and waited >= WAIT_MINUTES else "wait"
