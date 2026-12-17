# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merge queue moves of a landing tick: a declared cause fix's jump, a red base's dequeues and its gate clock.

``HandlerPrLandingQueuePlan.handle(ModelLandingQueuePlanRequest) -> ModelLandingQueuePlanResult`` (definition-B).

* A declared cause fix already queued on a merge queue base moves to the front, once per head per hour, and
  never while another fix on the same base jumped inside the hour and still holds the queue.
* A base a live PR reads red for a blocking check that a declared open fix fixes is gated: only the fix
  enqueues there, and every other queued entry is taken out, once per head per hour. A gate lifts when its fix
  head has held it for an hour, or when the fix reads red on its own checks.
* The caller performs each move through the enqueue and disarm operations and sends the outcome back in
  ``outcomes``; the result then carries the decision-log rows and the next memories.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final

from omnimarket.nodes.node_pr_landing_queue_plan_compute.models.model_landing_queue_plan import (
    ModelLandingQueuePlanRequest,
    ModelLandingQueuePlanResult,
    ModelQueueDequeue,
    ModelQueueGateMark,
    ModelQueueJump,
    ModelQueueLivePr,
    ModelQueueMark,
    ModelQueueRow,
)

QUEUE_JUMP_RETRY_S: Final[int] = 3600
RED_BASE_DEQUEUE_RETRY_S: Final[int] = 3600
RED_BASE_GATE_MAX_S: Final[int] = 3600


def _when(stamp: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _fresh(mark: ModelQueueMark | None, now: datetime, window: int) -> bool:
    at = _when(mark.at) if mark is not None else None
    return at is not None and (now - at).total_seconds() < window


def _red(rollup: str) -> bool:
    return rollup.upper() in ("FAILURE", "ERROR")


def gated_bases(
    live: dict[str, ModelQueueLivePr],
    fixes: dict[str, str],
    fix_checks: dict[str, tuple[str, ...]],
) -> dict[str, str]:
    """``repo:base -> cause fix``: a queue base a live PR reads red for a check a declared open fix fixes."""
    red: dict[str, set[str]] = {}
    for pr in live.values():
        if pr.base_key and pr.base_block_checks:
            red.setdefault(pr.base_key, set()).update(pr.base_block_checks)
    out: dict[str, str] = {}
    for short in sorted(fixes):
        lv = live.get(short)
        if lv is None or not lv.is_open:
            continue
        key = lv.base_key
        if (
            key
            and key not in out
            and lv.queue_base
            and red.get(key, set()) & set(fix_checks.get(short, ()))
        ):
            out[key] = short
    return out


def plan_landing_queue(
    request: ModelLandingQueuePlanRequest,
) -> ModelLandingQueuePlanResult:
    now = _when(request.now) or datetime.now(UTC)
    live = {lv.short: lv for lv in request.live}
    fixes = dict(request.declared_fixes)
    rows: list[ModelQueueRow] = []

    # the gate clock: a new fix or head restarts it, a base no longer gated is forgotten
    gated = gated_bases(live, fixes, request.fix_checks)
    clock: dict[str, ModelQueueGateMark] = {}
    expired: dict[str, str] = {}
    for key, fix in sorted(gated.items()):
        head = live[fix].head
        gprev = request.gate_memory.get(key)
        if gprev is None or (gprev.fix, gprev.head) != (fix, head):
            gprev = None
        since = gprev.since if gprev and _when(gprev.since) else request.now
        age = (now - (_when(since) or now)).total_seconds()
        lifted = age >= RED_BASE_GATE_MAX_S
        clock[key] = ModelQueueGateMark(fix=fix, head=head, since=since, expired=lifted)
        if not lifted:
            continue
        expired[key] = fix
        if not (gprev and gprev.expired):
            rows.append(
                ModelQueueRow(
                    kind="red_base_gate_expired",
                    subject=fix,
                    head_sha=head,
                    outcome="lifted",
                    red_base_gate=key,
                    detail=f"red base {key}: cause fix {fix} held it {int(age // 60)}m since {since} at "
                    f"head {head[:10]} without merging; the gate lifts and its peers enqueue",
                )
            )
    gates = {
        key: fix
        for key, fix in gated.items()
        if expired.get(key) != fix and not _red(live[fix].rollup)
    }

    # the jumps
    jump_mem = dict(request.jump_memory)
    jumps: list[ModelQueueJump] = []
    for short, why in fixes.items():
        lv = live.get(short)
        if (
            lv is None
            or not lv.is_open
            or not lv.queued
            or not lv.base
            or not lv.head
            or not lv.queue_base
        ):
            continue
        prev = jump_mem.get(short)
        if (
            _fresh(prev, now, QUEUE_JUMP_RETRY_S)
            and prev is not None
            and prev.head == lv.head
        ):
            continue
        repo = short.partition("#")[0]
        if any(
            o != short
            and o in fixes
            and o.partition("#")[0] == repo
            and _fresh(j, now, QUEUE_JUMP_RETRY_S)
            and (ol := live.get(o)) is not None
            and ol.is_open
            and ol.queued
            and ol.base == lv.base
            and ol.head == j.head
            for o, j in jump_mem.items()
        ):
            continue
        jumps.append(ModelQueueJump(short=short, head=lv.head, why=why))
        if (res := request.outcomes.get(f"queue_jump:{short}")) is not None:
            if res.outcome == "jumped":
                jump_mem[short] = ModelQueueMark(head=lv.head, at=request.now)
            rows.append(
                ModelQueueRow(
                    kind="queue_jump",
                    subject=short,
                    head_sha=lv.head,
                    outcome=res.outcome,
                    detail=f"{res.detail}; cause fix ({why})",
                )
            )

    # the dequeues of a gated base's peers
    dequeue_mem = dict(request.dequeue_memory)
    dequeues: list[ModelQueueDequeue] = []
    for short, lv in sorted(live.items()):
        if short in fixes or not lv.queued or not lv.is_open:
            continue
        key = lv.base_key
        gate_fix = gates.get(key) if key else None
        if not gate_fix or not lv.head:
            continue
        prev = dequeue_mem.get(short)
        if (
            prev is not None
            and prev.head == lv.head
            and _fresh(prev, now, RED_BASE_DEQUEUE_RETRY_S)
        ):
            continue
        dequeues.append(
            ModelQueueDequeue(short=short, head=lv.head, gate=key, fix=gate_fix)
        )
        if (res := request.outcomes.get(f"red_base_dequeue:{short}")) is not None:
            if res.outcome == "dequeued":
                dequeue_mem[short] = ModelQueueMark(head=lv.head, at=request.now)
            rows.append(
                ModelQueueRow(
                    kind="red_base_dequeue",
                    subject=short,
                    head_sha=lv.head,
                    outcome=res.outcome,
                    red_base_gate=key,
                    detail=f"{res.detail}; red base {key}: cause fix {gate_fix} enqueues alone".lstrip(
                        "; "
                    ),
                )
            )

    return ModelLandingQueuePlanResult(
        jumps=tuple(jumps),
        dequeues=tuple(dequeues),
        rows=tuple(rows),
        gates=gates,
        jump_memory={s: m for s, m in sorted(jump_mem.items()) if s in live},
        dequeue_memory={s: m for s, m in sorted(dequeue_mem.items()) if s in live},
        gate_memory=clock,
    )


class HandlerPrLandingQueuePlan:
    """Plan the tick's queue jump and red-base dequeues, and the memories they leave."""

    def handle(
        self, request: ModelLandingQueuePlanRequest
    ) -> ModelLandingQueuePlanResult:
        return plan_landing_queue(request)
