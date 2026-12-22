# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The strict-base update slot of a landing tick.

``HandlerPrLandingStrictSlot.handle(ModelStrictSlotRequest) -> ModelStrictSlotResult``. On a base that requires branches up
to date the tick updates one head, after its merges, and records the head it updated so the next tick can see whether the
fresh head's checks pass. This takes the strict plan's answer and the effect's outcomes and returns, in the order the
controller took its turns:

* the turn of each merge and update (``merge``, ``update_after_merges``, ``update_instead``, ``update_now``, ``deferred``);
* the decision-log row of each update-branch action, a deferred one included;
* the loose-base deferral: a head whose checks run or pass on a base that needs no update is not updated;
* the decision records with each deferred update's head released, so the next tick picks it again;
* the strict-slot record the next tick reads, and the green heads a strict base has left behind.

No clock beyond the request's, no I/O, no model: the record is written to the store by the caller.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from datetime import UTC
from typing import TYPE_CHECKING, Final, Protocol

from omnimarket.nodes.node_pr_landing_strict_slot_effect.models.model_strict_slot import (
    ModelSlotDecisionRecord,
    ModelSlotEntry,
    ModelSlotLive,
    ModelSlotOutcome,
    ModelSlotRow,
    ModelStrictSlotRequest,
    ModelStrictSlotResult,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

STAMP_FORMAT: Final[str] = "%Y-%m-%dT%H:%M:%SZ"
FRESH_KEEP: Final[int] = 5
_UPDATED_TO_RE: Final = re.compile(r"-> ([0-9a-f]{7,40})\b")
_SHA_RE: Final = re.compile(r"[0-9a-f]{40}")


def _short(subject: str) -> str:
    return subject.split("/", 1)[-1]


def _repo(short: str) -> str:
    return short.partition("#")[0]


def _conflicts(live: ModelSlotLive) -> bool:
    return (
        live.merge_state.upper() == "DIRTY" or live.mergeable.upper() == "CONFLICTING"
    )


def loose_updates(
    request: ModelStrictSlotRequest,
    deferred: dict[int, str],
    details: dict[int, str],
) -> None:
    """The update of a head whose checks run or pass waits when its base requires no branch up to date."""
    cands: dict[int, str] = {}
    for i, a in enumerate(request.actions):
        if a.kind != "update_branch" or i in deferred or "#" not in a.subject:
            continue
        lv = request.live.get(_short(a.subject))
        if (
            lv is None
            or not lv.base
            or _conflicts(lv)
            or lv.rollup.upper() not in ("PENDING", "SUCCESS")
        ):
            continue
        cands[i] = f"{_repo(_short(a.subject))}:{lv.base}"
    for i, key in cands.items():
        if request.strict_of.get(key) is False:
            short = _short(request.actions[i].subject)
            deferred[i] = key
            details[i] = (
                f"base {key} requires no branch up to date: {short} merges at its head once its checks "
                f"pass ({request.live[short].rollup.upper()} now), so no update"
            )


def read_strict_behind(request: ModelStrictSlotRequest) -> dict[str, str]:
    """The green heads read BLOCKED that are behind a base requiring branches up to date."""
    out: dict[str, str] = {}
    for short, lv in sorted(request.live.items()):
        if not lv.base:
            continue
        key = f"{_repo(short)}:{lv.base}"
        tip = request.tips.get(key, "")
        if (
            lv.state.upper() == "OPEN"
            and not _conflicts(lv)
            and lv.merge_state.upper() == "BLOCKED"
            and lv.rollup.upper() == "SUCCESS"
            and _SHA_RE.fullmatch(lv.head)
            and request.strict_of.get(key) is True
            and _SHA_RE.fullmatch(tip)
            and request.contains_base.get(short) is False
        ):
            out[short] = lv.head
    return out


def _slot_entry(row: ModelSlotEntry, now_ts: str) -> dict[str, object]:
    return {
        "from_head": row.from_head,
        "fresh": list(row.fresh),
        "strikes": list(row.strikes),
        "yielded": row.yielded,
        "pending": dict(row.pending) if row.pending else None,
        "updated_at": row.updated_at,
        "at": now_ts,
    }


def strict_slot_record(
    mem: Mapping[str, ModelSlotEntry],
    updated: list[tuple[str, str, str]],
    now_ts: str,
) -> dict[str, ModelSlotEntry]:
    """Record the successful strict-base updates, awaiting a fresh head unless the detail names it."""
    out: dict[str, dict[str, object]] = {
        short: _slot_entry(row, row.at or now_ts) for short, row in mem.items()
    }
    for short, from_head, detail in updated:
        prior = mem.get(short)
        entry = (
            _slot_entry(prior, now_ts)
            if prior
            else _slot_entry(ModelSlotEntry(), now_ts)
        )
        entry["from_head"] = from_head
        entry["updated_at"] = now_ts
        fresh = list(entry["fresh"])  # type: ignore[call-overload]
        m = _UPDATED_TO_RE.search(detail or "")
        if m:
            if m[1] not in fresh:
                fresh.append(m[1])
            entry["from_head"] = None
        entry["fresh"] = fresh[-FRESH_KEEP:]
        out[short] = entry
    return {short: ModelSlotEntry.model_validate(e) for short, e in out.items()}


def release_deferred_updates(
    request: ModelStrictSlotRequest, deferred: Mapping[int, str]
) -> tuple[ModelSlotDecisionRecord, ...]:
    """A deferred update was not made, so its head leaves the record of heads the node chose to update."""
    heads = {request.actions[i].subject: request.actions[i].head_sha for i in deferred}
    out = []
    for rec in request.records:
        head = heads.get(rec.pr)
        if head and head in rec.update_heads:
            rec = rec.model_copy(
                update={"update_heads": tuple(h for h in rec.update_heads if h != head)}
            )
        out.append(rec)
    return tuple(out)


def _deferred_row(
    request: ModelStrictSlotRequest, i: int, key: str | None, detail: str
) -> ModelSlotRow:
    a = request.actions[i]
    return ModelSlotRow(
        kind="update_branch",
        subject=a.subject,
        head_sha=a.head_sha,
        outcome="deferred",
        detail=detail,
        strict_deferred=True,
        strict_base=key,
    )


def _performed_row(
    request: ModelStrictSlotRequest,
    i: int,
    key: str | None,
    *,
    detail_prefix: str = "",
    strict_deferred: bool = False,
) -> ModelSlotRow:
    a = request.actions[i]
    res = request.results.get(i) or ModelSlotOutcome(outcome="unread")
    return ModelSlotRow(
        kind="update_branch",
        subject=a.subject,
        head_sha=a.head_sha,
        outcome=res.outcome,
        detail=f"{detail_prefix}{res.detail}"[: request.row_detail_chars],
        strict_deferred=strict_deferred,
        strict_base=key,
    )


def plan_strict_slot(request: ModelStrictSlotRequest) -> ModelStrictSlotResult:
    """Take each merge and update in the plan's order and return the rows, the release and the slot record."""
    plan = request.plan
    acts = request.actions
    now_ts = request.now.astimezone(UTC).strftime(STAMP_FORMAT)
    deferred = dict(plan.deferred_updates)
    details = dict(plan.details)
    loose_updates(request, deferred, details)
    merged_on: set[str] = set()
    updated_on: Counter[str] = Counter()
    landed = set(request.landed_fixes)
    gated = set(request.gated_fixes)
    turns: dict[int, str] = {}
    rows: dict[int, ModelSlotRow] = {}
    later: list[int] = []
    order = list(plan.order or range(len(acts)))
    for i in [*order, *range(len(order), len(acts))]:
        a = acts[i]
        if a.kind not in ("merge", "update_branch"):
            continue
        short = _short(a.subject)
        key = plan.base_of.get(i)
        yielded = short in plan.yielded
        holders = [
            s
            for s in plan.holding.get(key or "", ())
            if s not in landed and s not in gated
        ]
        released = i in plan.held and not holders
        if i in plan.held and holders and not (a.kind == "update_branch" and yielded):
            fix = holders[0]
            turns[i] = "deferred"
            rows[i] = _deferred_row(
                request,
                i,
                key,
                f"strict base {key}: cause fix {fix} goes first ({plan.fixes.get(fix, '')})",
            )
        elif a.kind == "merge":
            if (
                key is not None
                and key in merged_on
                and updated_on[key] < request.cap
                and not yielded
            ):
                updated_on[key] += 1
                turns[i] = "update_instead"
                rows[i] = _performed_row(
                    request,
                    i,
                    key,
                    detail_prefix=f"strict base {key}: ",
                    strict_deferred=True,
                )
            else:
                turns[i] = "merge"
                res = request.results.get(i)
                if key is not None and res and res.outcome in ("merged", "unknown"):
                    merged_on.add(key)
                    if short in plan.fixes:
                        landed.add(short)
        elif i in deferred and not (released and updated_on[key or ""] < request.cap):
            turns[i] = "deferred"
            base = deferred[i]
            rows[i] = _deferred_row(
                request,
                i,
                base,
                details.get(i)
                or f"strict base {base}: update-branch cap {request.cap} per tick reached; the node picks it again next tick",
            )
        elif key is not None:
            if released:
                updated_on[key] += 1
            turns[i] = "update_after_merges"
            later.append(i)
        else:
            turns[i] = "update_now"
            rows[i] = _performed_row(request, i, None)
    for i in later:
        rows[i] = _performed_row(request, i, plan.base_of[i])
    ordered_rows = tuple(
        rows[i]
        for i in sorted(
            rows, key=lambda n: (n in later, order.index(n) if n in order else n)
        )
    )
    updated = [
        (_short(r.subject), r.head_sha or "", r.detail)
        for r in ordered_rows
        if r.strict_base and r.outcome == "updated"
    ]
    return ModelStrictSlotResult(
        turns=turns,
        rows=ordered_rows,
        deferred_updates=deferred,
        released_records=release_deferred_updates(request, deferred),
        slot_record=strict_slot_record(plan.slot, updated, now_ts),
        strict_behind=read_strict_behind(request),
    )


class ProtocolStrictSlotStore(Protocol):
    """Where the strict-slot record lives between ticks: the settings store or the database, never a file on one host."""

    def write_slot_record(self, record: Mapping[str, ModelSlotEntry]) -> None: ...


class HandlerPrLandingStrictSlot:
    """The strict-base update slot: a changed record goes to the store the container provides, and the result carries it."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelStrictSlotRequest) -> ModelStrictSlotResult:
        result = plan_strict_slot(request)
        if result.slot_record:
            key: type = ProtocolStrictSlotStore
            store: ProtocolStrictSlotStore = self._container.get_service(key)
            store.write_slot_record(result.slot_record)
        return result


__all__: list[str] = [
    "HandlerPrLandingStrictSlot",
    "ProtocolStrictSlotStore",
    "loose_updates",
    "plan_strict_slot",
    "read_strict_behind",
    "release_deferred_updates",
    "strict_slot_record",
]
