# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Re-enqueue a green head the merge queue dropped, with no fix worker.

A head green on every check that the queue dropped has nothing on it for a worker to fix: the drop is the merge
group's (a flaky shard, a runner out of disk or time, or the entry ahead of it). Each new removal of such a head
(a new ``queue_ejected_at``) is granted one re-enqueue at once, ``MAX_GREEN_REQUEUES`` a head, and each grant and
the spend are returned as decision-log rows (kind ``green_requeue``). Past the budget the head is spent: it is gated
``GREEN_EJECTED_GATE`` (never a fix worker) and the queue-retry wait takes it from there. A new head starts its own
budget. Only a head GitHub reads MERGEABLE and CLEAN qualifies, and a removal held by a base-branch red that no
later group cleared waits for the base.

A drop whose group's first failed test (``queue_failed_test``, the caller's read) also failed the group of another
pull request of the same repository is refused: the head is not re-admitted, no budget is spent, and one row
(outcome ``shared_failure``) names the test and both pull requests. A mark keeps each pull request's failed test while
it is open at that head. A base-red drop and a transient drop are neither refused nor evidence.

A follower is re-admitted: a merge group holds the changes of the pull requests ahead (``queue_group_ahead``, the
caller's read), so when one of those already failed the same test, the drop is not refused and only the first pull
request of the chain that failed the test is held.

A head whose drop's first failed test already dropped it at this head (another removal time) is red on its own, not a
flaky group: it is not re-admitted, no budget is spent, one row (outcome ``repeat_failure``) names the test and both
removals, and the result lists it for a fix worker with the test in its brief, so the caller never gates it
``GREEN_EJECTED_GATE``. It holds for that head whatever its merge state, since a head red only on a check the base does
not require can still be enqueued. A follower's inherited failure is not counted.

The transient re-admission is decided here as well: a drop whose every failed merge-group job is a GitHub response
failure, a runner timeout or an unreachable host is re-admitted at once, ``MAX_TRANSIENT_REQUEUES`` a head.
Pure: it reads nothing and writes nothing; the marks are the caller's.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from omnimarket.nodes.node_landing_green_requeue_compute.models.model_landing_green_requeue import (
    ModelGreenRequeueFixWorker,
    ModelLandingGreenRequeueRequest,
    ModelLandingGreenRequeueResult,
)

OWNER = "OmniNode-ai"
MAX_GREEN_REQUEUES = 3
MAX_TRANSIENT_REQUEUES = 2
GREEN_EJECTED_GATE = "green_ejected"  # the worker gate of a green head the queue dropped: no fix worker, ever
_CLEAN = frozenset({"CLEAN", "HAS_HOOKS"})


def _green_open(lv: Any) -> bool:
    """An open head whose every check is green, that the queue removed for failed_checks at this head and that no
    base-branch red holds."""
    if (
        lv is None
        or str(getattr(lv, "state", "") or "").upper() != "OPEN"
        or not str(getattr(lv, "head", "") or "")
    ):
        return False
    if (
        not getattr(lv, "queue_rejected", False)
        or str(getattr(lv, "rollup", "") or "").upper() != "SUCCESS"
    ):
        return False
    bb = getattr(lv, "base_blocked", None)
    return not (isinstance(bb, Mapping) and bb.get("checks") and not bb.get("lifted"))


def green_ejected(lv: Any) -> bool:
    """Eligible for a green re-enqueue: ``_green_open``, MERGEABLE and CLEAN, and the removal time is known."""
    return (
        _green_open(lv)
        and str(getattr(lv, "mergeable", "") or "").upper() == "MERGEABLE"
        and str(getattr(lv, "merge_state", "") or "").upper() in _CLEAN
        and bool(str(getattr(lv, "queue_ejected_at", "") or ""))
    )


def _row(short: str, head: str, outcome: str, n: int, ejected: str) -> dict[str, Any]:
    """A ``green_requeue`` decision row; ``_shared_row`` replaces the detail of a ``shared_failure``."""
    if outcome == "readmitted":
        detail = (
            f"green on every check and CLEAN, removed from the merge queue at {ejected} (failed_checks): "
            f"re-enqueue {n} of {MAX_GREEN_REQUEUES} at this head, no fix worker"
        )
    else:
        detail = (
            f"green on every check and CLEAN, removed from the merge queue at {ejected} (failed_checks) after "
            f"{MAX_GREEN_REQUEUES} re-enqueues at this head: spent, gated {GREEN_EJECTED_GATE} (no fix worker), "
            "the queue-retry wait and the head-cap escalation take it"
        )
    return {
        "kind": "green_requeue",
        "subject": f"{OWNER}/{short}",
        "head_sha": head,
        "lease_id": None,
        "outcome": outcome,
        "detail": detail,
        "requeue_n": n,
        "requeue_max": MAX_GREEN_REQUEUES,
        "ejected_at": ejected,
    }


def _group_failed_test(lv: Any) -> str:
    """The first failed test of the group that dropped this open head, when the failure is the group's own: a base red
    (``base_blocked``, lifted or not) and a transient drop say nothing about the test."""
    if (
        lv is None
        or str(getattr(lv, "state", "") or "").upper() != "OPEN"
        or not getattr(lv, "queue_rejected", False)
        or not str(getattr(lv, "queue_ejected_at", "") or "")
        or getattr(lv, "base_blocked", None)
        or queue_transient_of_live(lv)
    ):
        return ""
    return str(getattr(lv, "queue_failed_test", "") or "")


def _marks_at_live_head(
    prev: Mapping[str, Mapping[str, Any]], live: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """One mark per open pull request at its live head, with this tick's failed test of its dropping group."""
    marks: dict[str, dict[str, Any]] = {}
    for short, lv in live.items():
        head = str(getattr(lv, "head", "") or "")
        if not head or str(getattr(lv, "state", "") or "").upper() != "OPEN":
            continue
        mark = dict(prev.get(short) or {})
        if mark.get("head") != head:
            mark = {"head": head, "n": 0}
        failed = _group_failed_test(lv)
        if failed:
            mark.update(
                failed_test=failed, failed_at=str(getattr(lv, "queue_ejected_at", ""))
            )
        marks[short] = mark
    return marks


def _shared_with(short: str, test: str, marks: Mapping[str, Mapping[str, Any]]) -> str:
    """Another pull request of the same repository whose group ``test`` also failed, or ``""``."""
    repo = short.partition("#")[0]
    return next(
        (
            other
            for other, mark in sorted(marks.items())
            if other != short
            and other.partition("#")[0] == repo
            and mark.get("failed_test") == test
        ),
        "",
    )


def _follows(lv: Any, test: str, marks: Mapping[str, Mapping[str, Any]]) -> bool:
    """A pull request ahead of this head in its dropping group already failed ``test``."""
    return any(
        marks.get(ahead, {}).get("failed_test") == test
        for ahead in getattr(lv, "queue_group_ahead", ()) or ()
    )


def _shared_row(
    short: str, head: str, other: str, test: str, n: int, ejected: str
) -> dict[str, Any]:
    row = _row(short, head, "shared_failure", n, ejected)
    row.update(
        failed_test=test,
        other_subject=f"{OWNER}/{other}",
        detail=(
            f"removed from the merge queue at {ejected} (failed_checks): the group's first failed test {test} failed "
            f"the groups of both {OWNER}/{short} and {OWNER}/{other}: not re-enqueued"
        ),
    )
    return row


def _repeat_of(mark: dict[str, Any], test: str, ejected: str) -> dict[str, Any] | None:
    """Record this removal under ``test``; the repeat it makes when ``test`` already dropped this head, else None."""
    drops = dict(mark.get("own_drops") or {})
    first = drops.setdefault(test, ejected)
    mark["own_drops"] = drops
    if first == ejected:
        return None
    return {"failed_test": test, "removals": [first, ejected]}


def _repeat_row(
    short: str, head: str, repeat: Mapping[str, Any], n: int
) -> dict[str, Any]:
    test = repeat["failed_test"]
    first, ejected = repeat["removals"]
    row = _row(short, head, "repeat_failure", n, ejected)
    row.update(
        failed_test=test,
        first_ejected_at=first,
        detail=(
            f"removed from the merge queue at {first} and again at {ejected} (failed_checks), both times on the "
            f"first failed test {test} at this head: not re-enqueued, to a fix worker"
        ),
    )
    return row


def _fix_worker(mark: Mapping[str, Any]) -> ModelGreenRequeueFixWorker:
    test = mark["repeat"]["failed_test"]
    first, again = mark["repeat"]["removals"]
    return ModelGreenRequeueFixWorker(
        head=mark["head"],
        failed_test=test,
        removals=(first, again),
        brief=(
            f"The merge queue removed this head at {first} and again at {again}, both times on the first failed "
            f"test {test}. Fix that failure; do not re-enqueue this head."
        ),
    )


def green_requeue_next(
    prev: Mapping[str, Mapping[str, Any]],
    live: Mapping[str, Any],
    *,
    now: str,
) -> tuple[
    dict[str, dict[str, Any]],
    set[str],
    list[dict[str, Any]],
    dict[str, ModelGreenRequeueFixWorker],
]:
    """The next ``green_requeue`` marks, the PRs re-admitted this tick, the decision rows of this tick's grants,
    spends, shared-failure and repeat-failure refusals, and the heads owed a fix worker. A mark is kept while its PR is open at the same head, so a tick that reads the head otherwise (pending,
    unread) does not reset its count."""
    out: dict[str, dict[str, Any]] = {}
    readmit: set[str] = set()
    rows: list[dict[str, Any]] = []
    fix_worker: dict[str, ModelGreenRequeueFixWorker] = {}
    marks = _marks_at_live_head(prev, live)
    for short, mark in sorted(marks.items()):
        lv = live[short]
        test = _group_failed_test(lv)
        if test and not _follows(lv, test, marks):
            repeat = _repeat_of(mark, test, str(lv.queue_ejected_at))
            if repeat and not mark.get("repeat"):
                mark["repeat"] = repeat
                rows.append(
                    _repeat_row(short, mark["head"], repeat, int(mark.get("n") or 0))
                )
        if mark.get("repeat"):
            fix_worker[short] = _fix_worker(mark)
            out[short] = mark
            continue
        if not green_ejected(lv):
            if short in prev or mark.get("failed_test"):
                out[short] = mark
            continue
        head = str(lv.head)
        ejected = str(lv.queue_ejected_at)
        n = int(mark.get("n") or 0)
        other = (
            _shared_with(short, test, marks)
            if test and not _follows(lv, test, marks)
            else ""
        )
        if other:
            if mark.get("shared_at") != ejected:
                mark["shared_at"] = ejected
                rows.append(_shared_row(short, head, other, test, n, ejected))
        else:
            if mark.get("ejected_at") != ejected:
                if n < MAX_GREEN_REQUEUES:
                    mark.update(ejected_at=ejected, n=n + 1, since=now)
                    rows.append(_row(short, head, "readmitted", n + 1, ejected))
                elif mark.get("spent_at") != ejected:
                    mark["spent_at"] = ejected
                    rows.append(_row(short, head, "spent", n, ejected))
            if mark.get("ejected_at") == ejected:
                readmit.add(short)
        out[short] = mark
    return out, readmit, rows, fix_worker


def queue_transient_of_live(live: Any) -> dict[str, Any]:
    """The live reader's transient-ejection record of a queue-rejected head (``landing_github.transient_ejection_of``)."""
    if live is None or not getattr(live, "queue_rejected", False):
        return {}
    tr = getattr(live, "queue_transient", None)
    return dict(tr) if isinstance(tr, Mapping) and tr.get("ejected_at") else {}


def transient_requeue_next(
    prev: Mapping[str, Mapping[str, Any]],
    live: Mapping[str, Any],
    *,
    now: str,
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """The sidecar's ``queue_transient`` and the PRs re-admitted this tick after a transient merge-queue ejection.

    Only an open head whose own checks are green, ejected by the queue, not held by a base-branch red, and whose
    ejecting group failed only on GitHub response failures is eligible. Each new ejection of the head (a new
    ``ejected_at``) is granted one re-admission at once, up to ``MAX_TRANSIENT_REQUEUES`` a head; a granted head stays
    re-admitted until the queue ejects it again. A new head starts its own count."""
    out: dict[str, dict[str, Any]] = {}
    readmit: set[str] = set()
    for short, lv in sorted(live.items()):
        tr = queue_transient_of_live(lv)
        if not tr or not _green_open(lv):
            continue
        head = str(getattr(lv, "head", "") or "")
        mark = dict(prev.get(short) or {})
        if mark.get("head") != head:
            mark = {"head": head, "n": 0}
        ejected = str(tr["ejected_at"])
        n = int(mark.get("n") or 0)
        if mark.get("ejected_at") != ejected and n < MAX_TRANSIENT_REQUEUES:
            mark.update(
                ejected_at=ejected,
                n=n + 1,
                since=now,
                checks=sorted(str(c) for c in tr.get("checks") or ()),
            )
        if mark.get("ejected_at") == ejected:
            readmit.add(short)
        out[short] = mark
    return out, readmit


class HandlerLandingGreenRequeue:
    def handle(
        self, request: ModelLandingGreenRequeueRequest
    ) -> ModelLandingGreenRequeueResult:
        green, green_readmit, rows, fix_worker = green_requeue_next(
            request.green, request.live, now=request.now
        )
        transient, transient_readmit = transient_requeue_next(
            request.transient, request.live, now=request.now
        )
        return ModelLandingGreenRequeueResult(
            green=green,
            green_readmit=frozenset(green_readmit),
            transient=transient,
            transient_readmit=frozenset(transient_readmit - fix_worker.keys()),
            rows=tuple(rows),
            fix_worker=fix_worker,
        )
