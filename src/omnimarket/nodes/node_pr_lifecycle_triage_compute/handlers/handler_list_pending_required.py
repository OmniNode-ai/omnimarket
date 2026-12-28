# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The required contexts still running on a head (pure, definition-B).

A red PR whose required contexts are still running gets no worker yet (worker 2945 on omnibase_infra#4576 found only
``CI Summary`` pending). An unread required set fails closed (any pending check holds); a context pending longer than
the contract's ``pending_required.bound_minutes`` holds nothing.

A context whose red copy a newer run has not reached yet is still running too (OMN-19998). Marking a draft ready starts
a new run at the same head, and the draft run's ``CI Summary`` and ``lint`` stay red until that run gets to them:
omnimarket#9298, #9352, #9443 and #9445 were each given two workers that found nothing to repair. A red counts only when
it is the newest run's: no check is running that started after it ended, or nothing shows a newer run of its workflow.
These names have no age bound, which is a pending context's: the newer run's own checks end, or go red and count.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_landing_red_facts import (
    LANDING_AGGREGATE_CHECKS,
    REVIEWER_POOL_RE,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_pending_required_facts import (
    ModelPendingRequiredFacts,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_pending_required_policy import (
    ModelPendingRequiredPolicy,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_pending_required_verdict import (
    ModelPendingRequiredVerdict,
)

# The controller's decision runtime holds pydantic and this node's files only, so the one setting is read from
# the contract through the module's own loader, with no YAML parser.
_BOUND_RE = re.compile(
    r"^pending_required:[ \t]*\n(?:[ \t]*#.*\n)*[ \t]+bound_minutes:[ \t]*([0-9.]+)[ \t]*$",
    re.MULTILINE,
)


def load_pending_required_policy(
    contract_text: str | None = None,
) -> ModelPendingRequiredPolicy:
    """``pending_required.bound_minutes`` of the node's packaged contract, or of ``contract_text``; absent refuses."""
    if contract_text is None:
        loader: Any = globals()["__loader__"]
        node_dir = __file__.rpartition("handlers")[0]
        contract_text = loader.get_data(f"{node_dir}contract.yaml").decode("utf-8")
    found = _BOUND_RE.search(contract_text)
    if found is None:
        raise ValueError("contract declares no pending_required.bound_minutes")
    return ModelPendingRequiredPolicy(bound_minutes=float(found.group(1)))


def _hours_between(earlier: str, later: str) -> float | None:
    try:
        a = datetime.strptime(earlier, "%Y-%m-%dT%H:%M:%SZ")
        b = datetime.strptime(later, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    return (b - a).total_seconds() / 3600


def reds_awaiting_newer_run(ci: Mapping[str, Any], head: str) -> list[str]:
    """The record's reds at ``head`` (sorted) when none of them counts yet, else ``[]``.

    A red does not count yet when a check is running that started after it ended and either its run has a job with a
    newer passing copy (``stale_red`` lists its run id under another name: a newer run of that workflow exists) or it is
    a summary check (``LANDING_AGGREGATE_CHECKS``), which is red only when a check it sums up is red by this rule. One
    red that counts returns ``[]``; with nothing running every red stands. The hostile-review reds are set aside, as
    everywhere in the landing red rules."""
    if not head or ci.get("sha") != head:
        return []
    rows = [r for r in ci.get("runs") or () if len(r) > 3]
    running = [str(r[3] or "") for r in rows if r[1] != "completed"]
    ended = {str(r[0]): str(r[3] or "") for r in rows if r[1] == "completed"}
    run_of = {str(f[0]): str(f[2]) for f in ci.get("red_facts") or () if f[2]}
    replaced = {(str(n), str(i)) for n, ids in ci.get("stale_red") or () for i in ids}
    aggregates = {n.casefold() for n in LANDING_AGGREGATE_CHECKS}
    reds = sorted(
        str(n) for n in ci.get("red") or () if not REVIEWER_POOL_RE.search(str(n))
    )
    for name in reds:
        at = ended.get(name)
        # a running check with no start stamp is a queued one, so it is newer
        if not at or not any(not s or s > at for s in running):
            return []
        run = run_of.get(name)
        superseded = any(i == run and n != name for n, i in replaced)
        if not superseded and name.casefold() not in aggregates:
            return []
    return reds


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


class HandlerListPendingRequired:
    """The required contexts still running on a head (pure, definition-B): the pending ones, and the reds of
    ``reds_awaiting_newer_run``, whose context is still being decided."""

    def handle(self, request: ModelPendingRequiredFacts) -> ModelPendingRequiredVerdict:
        ci = request.ci.model_dump(exclude_unset=True)
        pending = pending_required_of(
            ci,
            request.head,
            request.required,
            now=request.now,
            bound_minutes=load_pending_required_policy().bound_minutes,
        )
        waiting = reds_awaiting_newer_run(ci, request.head)
        return ModelPendingRequiredVerdict(pending=tuple(sorted({*pending, *waiting})))


__all__: list[str] = [
    "HandlerListPendingRequired",
    "load_pending_required_policy",
    "pending_required_of",
    "reds_awaiting_newer_run",
]
