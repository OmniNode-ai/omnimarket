# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing controller's red class of one head, in first-match order (pure, definition-B).

``classify_red`` is the controller's rule, unchanged: the ci-watch class of one head from its red check names
and the watcher's ``[name, status, conclusion, completed_at]`` rows. ``edge_fired`` is
``fired_edge_graded_stale``: every predecessor merged after this red was graded, so a red that includes a
change-control check is a stale grade and earns the one whole-run rerun (the landing decision caps it at one per
head; a red that survives it goes to a worker). ``cancelled`` is the head's cancelled check copies, passed only
under a decision node that declares the stale-refresh seam (OMN-20508): with no failed name and one of them, the
red is the cancelled copies', never ``product``. ``stale_fleet`` is a red whose failing check's job log names
runner label sets carried ONLY by offline runners, once fleet-status reads those labels carried by an online
runner: it earns the controller's one whole-run rerun per head and never a fix worker. A head whose only
reds are aggregate jobs (the request's declared ``aggregate_checks``), with a cancelled job and no failed
one, is ``runner_saturation``: the aggregate is red because a sibling was cut. The watcher rows carry no run id,
so the siblings read are every job on the head.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from omnimarket.nodes.node_pr_lifecycle_triage_compute.handlers.handler_classify_cascade_checks import (
    REVIEWER_POOL_RE,
    SUMMARY_CHECK_RE,
    is_cascade_check,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.enum_landing_red_class import (
    EnumLandingRedClass,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_landing_red_facts import (
    LANDING_AGGREGATE_CHECKS,
    ModelLandingRedFacts,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_landing_red_verdict import (
    ModelLandingRedVerdict,
)

# A job log line is ``<ISO timestamp> <text>``; the runner-label gate prints a ``labels:`` line and, on the next
# line, a ``status:`` line for each runs-on label set it judged.
_STAMP = r"^(?:\S+Z\s+)?"
_LABELS_RE = re.compile(_STAMP + r"labels:\s+(?P<labels>.+?)\s*$")
_STATUS_RE = re.compile(_STAMP + r"status:\s+(?P<status>.+)$")
OFFLINE_ONLY_PHRASE = "carried ONLY by offline runner"
_FAILED = frozenset({"failure", "timed_out", "action_required", "startup_failure"})


def offline_only_label_sets(log: str) -> tuple[frozenset[str], ...]:
    """The distinct label sets a job log says are carried ONLY by offline runners, sorted by their labels."""
    lines = [ln for ln in log.splitlines() if ln.strip()]
    found: set[frozenset[str]] = set()
    for index in range(len(lines) - 1):
        line, following = lines[index], lines[index + 1]
        labels = _LABELS_RE.match(line)
        status = _STATUS_RE.match(following)
        if labels is None or status is None:
            continue
        if OFFLINE_ONLY_PHRASE not in status.group("status"):
            continue
        names = frozenset(
            part.strip() for part in labels.group("labels").split(",") if part.strip()
        )
        if names:
            found.add(names)
    return tuple(sorted(found, key=sorted))


def is_stale_fleet(
    checks: Iterable[str],
    failure_logs: Mapping[str, str | None] | None,
    online_runner_labels: Sequence[Sequence[str]] | None,
) -> bool:
    """Every red check's log names offline-only label sets and an online runner carries each set whole.

    An unread fleet (``online_runner_labels`` None), a check with no log, a log that names no offline-only
    label set, and a label set no single online runner carries whole are all False: those reds keep their
    existing class.
    """
    names = [str(c) for c in checks]
    if not names or failure_logs is None or online_runner_labels is None:
        return False
    online = [frozenset(labels) for labels in online_runner_labels]
    for name in names:
        log = failure_logs.get(name)
        if log is None:
            return False
        wanted = offline_only_label_sets(log)
        if not wanted:
            return False
        if not all(any(w <= runner for runner in online) for w in wanted):
            return False
    return True


def is_aggregate_of_cancelled(
    reds: Sequence[str],
    runs: Iterable[Any],
    cancelled: Iterable[str],
    aggregate_checks: Iterable[str],
) -> bool:
    """Every red is a declared aggregate, some other job was cancelled and no other job failed.

    The hostile-review family is no sibling either way: it is set aside as everywhere in ``classify_red``.
    """
    aggregates = {n.casefold() for n in aggregate_checks}
    if not reds or any(n.casefold() not in aggregates for n in reds):
        return False
    siblings = [
        (str(r[0]), str(r[2] or "").lower())
        for r in runs
        if isinstance(r, (list, tuple)) and len(r) >= 3
    ]
    siblings += [(str(n), "cancelled") for n in cancelled]
    outcomes = {
        conclusion
        for name, conclusion in siblings
        if name.casefold() not in aggregates and not REVIEWER_POOL_RE.search(name)
    }
    return "cancelled" in outcomes and not outcomes & _FAILED


def classify_red(
    red: Iterable[str],
    runs: Iterable[Any],
    *,
    companion_merged: bool,
    edge_fired: bool = False,
    annotations: Mapping[str, str | None] | None = None,
    cancelled: Iterable[str] = (),
    failure_logs: Mapping[str, str | None] | None = None,
    online_runner_labels: Sequence[Sequence[str]] | None = None,
    aggregate_checks: Iterable[str] = LANDING_AGGREGATE_CHECKS,
) -> str:
    """The ci-watch red class of one head, from its red check names and its runs."""
    names = [str(n) for n in red]
    runs = list(runs)
    cancelled = tuple(cancelled)
    concl = {
        str(r[0]): str(r[2] or "").lower()
        for r in runs
        if isinstance(r, (list, tuple)) and len(r) >= 3
    }
    real = [n for n in names if not SUMMARY_CHECK_RE.match(n)]
    if not real:
        real = names
    if not real:
        if cancelled:
            return "cancelled_producer"
        outcomes = {
            str(r[2] or "").lower()
            for r in runs
            if isinstance(r, (list, tuple)) and len(r) >= 3
        }
        if "cancelled" in outcomes and not outcomes & {
            "failure",
            "timed_out",
            "action_required",
            "startup_failure",
        }:
            return "cancelled_producer"
        return "product"
    if all(REVIEWER_POOL_RE.search(n) for n in real):
        return "reviewer_pool"
    real = [n for n in real if not REVIEWER_POOL_RE.search(n)]
    outcomes = {concl.get(n, "failure") for n in real}
    if outcomes <= {"cancelled"}:
        return "cancelled_producer"
    if outcomes <= {"timed_out", "cancelled"} and "timed_out" in outcomes:
        return "runner_saturation"
    if is_aggregate_of_cancelled(real, runs, cancelled, aggregate_checks):
        return "runner_saturation"
    if companion_merged and all(is_cascade_check(n, runs, annotations) for n in real):
        return "cascade"
    if edge_fired and any(is_cascade_check(n, runs, annotations) for n in real):
        return "cascade"
    if is_stale_fleet(real, failure_logs, online_runner_labels):
        return "stale_fleet"
    return "product"


class HandlerClassifyLandingRed:
    """The red class of one head, and the reds a worker is told of (pure, definition-B)."""

    def handle(self, request: ModelLandingRedFacts) -> ModelLandingRedVerdict:
        return ModelLandingRedVerdict(
            red_class=EnumLandingRedClass(
                classify_red(
                    request.red,
                    request.runs,
                    companion_merged=request.companion_merged,
                    edge_fired=request.edge_fired,
                    annotations=request.annotations,
                    cancelled=request.cancelled,
                    failure_logs=request.failure_logs,
                    online_runner_labels=request.online_runner_labels,
                    aggregate_checks=request.aggregate_checks,
                )
            ),
            worker_reds=tuple(n for n in request.red if not REVIEWER_POOL_RE.search(n)),
        )


__all__: list[str] = [
    "OFFLINE_ONLY_PHRASE",
    "HandlerClassifyLandingRed",
    "classify_red",
    "is_aggregate_of_cancelled",
    "is_stale_fleet",
    "offline_only_label_sets",
]
