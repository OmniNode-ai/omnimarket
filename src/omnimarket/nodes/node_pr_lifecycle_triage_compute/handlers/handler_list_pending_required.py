# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The required contexts still running on a head (pure, definition-B).

A red PR whose required contexts are still running gets no worker yet (worker 2945 on omnibase_infra#4576 found only
``CI Summary`` pending). An unread required set fails closed (any pending check holds); a context pending longer than
the contract's ``pending_required.pending_bound_minutes`` holds nothing.

A summary check left red by an older run is still being decided too (OMN-19998). Marking a draft ready starts a new run
at the same head, and the draft run's ``CI Summary`` and ``lint`` stay red until that run gets to them:
omnimarket#9298, #9352, #9443 and #9445 were each given two workers that found nothing to repair. The proof of a newer
run is a check the summary waits for (``pending_required.summed_checks``) still running in a later workflow run than the
summary's own. A time proves nothing: where ``CI Summary`` polls and ends at the first red gate, splits of the same run
start after it. It holds for up to ``pending_required.bound_minutes``, set apart from the pending context's bound
because a test split may run longer than an ordinary check should stay pending.

Where the watcher names the runs' workflows (``run_workflows``, OMN-27211), a later run of the summary's own workflow at
the head is the newer run, and then any check queued or running there holds the summary, whichever workflow posted it.
The pattern is only for a run whose workflow is not named.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_pending_required_facts import (
    ModelPendingRequiredFacts,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_pending_required_policy import (
    ModelPendingRequiredPolicy,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_pending_required_verdict import (
    ModelPendingRequiredVerdict,
)

# The controller's decision runtime holds pydantic and this node's files only, so the settings are read from
# the contract through the module's own loader, with no YAML parser.
_BOUND_RE = re.compile(
    r"^pending_required:[ \t]*\n(?:[ \t]*#.*\n)*[ \t]+bound_minutes:[ \t]*([0-9.]+)[ \t]*$",
    re.MULTILINE,
)
_PENDING_BOUND_RE = re.compile(
    r"^[ \t]+pending_bound_minutes:[ \t]*([0-9.]+)[ \t]*$", re.MULTILINE
)
# one line of JSON, which is also a YAML mapping
_SUMMED_RE = re.compile(r"^[ \t]+summed_checks:[ \t]*(\{.*\})[ \t]*$", re.MULTILINE)


def load_pending_required_policy(
    contract_text: str | None = None,
) -> ModelPendingRequiredPolicy:
    """The ``pending_required`` block of the node's packaged contract, or of ``contract_text``; absent refuses."""
    if contract_text is None:
        loader: Any = globals()["__loader__"]
        node_dir = __file__.rpartition("handlers")[0]
        contract_text = loader.get_data(f"{node_dir}contract.yaml").decode("utf-8")
    found = _BOUND_RE.search(contract_text)
    if found is None:
        raise ValueError("contract declares no pending_required.bound_minutes")
    pending = _PENDING_BOUND_RE.search(contract_text)
    if pending is None:
        raise ValueError("contract declares no pending_required.pending_bound_minutes")
    summed = _SUMMED_RE.search(contract_text)
    if summed is None:
        raise ValueError("contract declares no pending_required.summed_checks")
    return ModelPendingRequiredPolicy(
        bound_minutes=float(found.group(1)),
        pending_bound_minutes=float(pending.group(1)),
        summed_checks=summed.group(1),
    )


def _hours_between(earlier: str, later: str) -> float | None:
    try:
        a = datetime.strptime(earlier, "%Y-%m-%dT%H:%M:%SZ")
        b = datetime.strptime(later, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    return (b - a).total_seconds() / 3600


def pending_required_of(
    ci: Mapping[str, Any],
    head: str,
    required: Iterable[str] | None,
    *,
    now: str,
    bound_minutes: float,
) -> list[str]:
    """The required contexts still running on ``head`` (sorted), from the watcher record at that head.

    ``required`` None (unread) counts every pending check. A context's age starts at its newest
    run-row stamp, or at the record's ``last_red_completed_at`` when no copy has one; a context
    strictly past ``bound_minutes`` holds nothing, so a stuck run never parks a PR for good."""
    if not head or ci.get("sha") != head:
        return []
    started: dict[str, str] = {}
    names = {str(n) for n in ci.get("pending") or ()}
    for r in ci.get("runs") or ():
        if (
            isinstance(r, (list, tuple))
            and len(r) >= 2
            and str(r[1] or "").lower() != "completed"
        ):
            n = str(r[0])
            names.add(n)
            stamp = str((r[3] if len(r) > 3 else "") or "")
            if stamp and stamp > started.get(n, ""):
                started[n] = stamp
    if required is not None:
        names &= {str(n) for n in required}
    fallback = str(ci.get("last_red_completed_at") or "")
    out = []
    for n in sorted(names):
        stamp = started.get(n) or fallback
        age = _hours_between(stamp, now) if stamp else None
        if age is not None and age > bound_minutes / 60.0:
            continue
        out.append(n)
    return out


def _run_number(value: Any) -> int:
    """A workflow run id as a number (a later run has a higher one), 0 for a check no known run posted."""
    text = str(value or "")
    try:
        return int(text) if text.isdecimal() else 0
    except (
        ValueError
    ):  # A decimal beyond the interpreter's conversion limit is not a run id.
        return 0


def reds_awaiting_newer_run(
    ci: Mapping[str, Any],
    head: str,
    required: Iterable[str] | None,
    *,
    now: str,
    policy: ModelPendingRequiredPolicy,
) -> list[str]:
    """The required reds at ``head`` when each is a summary with a newer run going, else ``[]``.

    A newer run is going when a check is queued or running within the bound (a queued one with no start stamp aged from
    the summary's end) and either a later run of the summary's own workflow is at the head, or, where a workflow name is
    unread, that check is one the summary waits for in a later run than its own. An unknown run on either side is no
    newer run. A red that is not required neither holds nor frees the head. ``required`` None (unread) counts every
    red."""
    ended = {str(r[0]): r for r in ci.get("red_facts") or () if len(r) > 3}
    run_of = {
        str(r[0]): _run_number(r[1])
        for r in ci.get("pending_facts") or ()
        if len(r) > 1
    }
    workflow = {
        _run_number(r[0]): str(r[1])
        for r in ci.get("run_workflows") or ()
        if len(r) > 1 and r[1]
    }
    needed = None if required is None else {str(n) for n in required}
    reds = [str(n) for n in ci.get("red") or () if needed is None or str(n) in needed]
    for name in reds:
        run_id, at = ended.get(name, (name, None, None, None))[2:4]
        own, summed = _run_number(run_id), policy.summed_checks.get(name)
        if not own or not at or summed is None:
            return []
        # A pending fact can arrive before the run row with its start stamp.
        # Only checks with a run id can establish that this is a later run.
        going = pending_required_of(
            {**ci, "pending": run_of.keys(), "last_red_completed_at": at},
            head,
            None,
            now=now,
            bound_minutes=policy.bound_minutes,
        )
        mine = workflow.get(own)
        if going and mine and any(r > own and w == mine for r, w in workflow.items()):
            continue
        if not any(
            re.search(summed, n)
            and run_of.get(n, 0) > own
            # two named workflows were compared above; the pattern only stands in for an unread name
            and not (mine and run_of[n] in workflow)
            for n in going
        ):
            return []
    return reds


class HandlerListPendingRequired:
    """The required contexts still running on a head (pure, definition-B): the pending ones, and the reds of
    ``reds_awaiting_newer_run``, whose context is still being decided."""

    def handle(self, request: ModelPendingRequiredFacts) -> ModelPendingRequiredVerdict:
        ci = request.ci.model_dump(exclude_unset=True)
        policy = load_pending_required_policy()
        pending = pending_required_of(
            ci,
            request.head,
            request.required,
            now=request.now,
            bound_minutes=policy.pending_bound_minutes,
        )
        waiting = reds_awaiting_newer_run(
            ci, request.head, request.required, now=request.now, policy=policy
        )
        return ModelPendingRequiredVerdict(pending=tuple(sorted({*pending, *waiting})))


__all__: list[str] = [
    "HandlerListPendingRequired",
    "load_pending_required_policy",
    "pending_required_of",
    "reds_awaiting_newer_run",
]
