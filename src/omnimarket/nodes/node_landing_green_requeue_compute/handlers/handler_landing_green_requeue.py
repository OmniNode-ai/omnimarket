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

The transient re-admission is decided here as well: a drop whose every failed merge-group job is a GitHub response
failure, a runner timeout or an unreachable host is re-admitted at once, ``MAX_TRANSIENT_REQUEUES`` a head.
Pure: it reads nothing and writes nothing; the marks are the caller's.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from omnimarket.nodes.node_landing_green_requeue_compute.models.model_landing_green_requeue import (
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


def green_requeue_next(
    prev: Mapping[str, Mapping[str, Any]],
    live: Mapping[str, Any],
    *,
    now: str,
) -> tuple[dict[str, dict[str, Any]], set[str], list[dict[str, Any]]]:
    """The next ``green_requeue`` marks, the PRs re-admitted this tick, and the decision rows of this tick's grants and
    spends. A mark is kept while its PR is open at the same head, so a tick that reads the head otherwise (pending,
    unread) does not reset its count."""
    out: dict[str, dict[str, Any]] = {}
    readmit: set[str] = set()
    rows: list[dict[str, Any]] = []
    for short, lv in sorted(live.items()):
        head = str(getattr(lv, "head", "") or "") if lv is not None else ""
        mark = dict(prev.get(short) or {})
        if not green_ejected(lv):
            if (
                mark
                and mark.get("head") == head
                and str(getattr(lv, "state", "") or "").upper() == "OPEN"
            ):
                out[short] = mark
            continue
        ejected = str(lv.queue_ejected_at)
        if mark.get("head") != head:
            mark = {"head": head, "n": 0}
        n = int(mark.get("n") or 0)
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
    return out, readmit, rows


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
        green, green_readmit, rows = green_requeue_next(
            request.green, request.live, now=request.now
        )
        transient, transient_readmit = transient_requeue_next(
            request.transient, request.live, now=request.now
        )
        return ModelLandingGreenRequeueResult(
            green=green,
            green_readmit=frozenset(green_readmit),
            transient=transient,
            transient_readmit=frozenset(transient_readmit),
            rows=tuple(rows),
        )
