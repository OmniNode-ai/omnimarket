# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The judge of queue histories: counts and the stored line, nothing else.

It never calls the reducer and never compares an expected next row. It reads a
``View`` of the line and of every launch, before and after one step, and names
what is wrong. The same code judges the model's own paths and the world around
the real reducer.
"""

from __future__ import annotations

from typing import NamedTuple

from tests.nodes.node_placer_row_reducer import queue_model as qm


class Run(NamedTuple):
    """One launch: what it was sent with and what became of it."""

    gid: int
    rev: int
    att: int
    approved: bool
    ran: bool
    rcpt: str
    st: str
    slot: str
    copy: bool


class View(NamedTuple):
    """The stored line, and the launches, as anybody could count them."""

    phase: str  # open, leased, in_review, done, withdrawn
    rev: int
    att: int
    allowed: int
    mark: int  # send number of the standing assignment, 0 for none
    consumed: bool
    runs: tuple[Run, ...]


# the names of the faults, in words
APPROVED_TWICE = "two approvals for one grant"
STARTED_TWICE_GRANT = "two executions for one grant"
STARTED_TWICE_ATTEMPT = "two executions for one revision and attempt"
STARTED_UNAPPROVED = "an execution without an approval"
UNRESOLVED_DROPPED = "a started run with no receipt left the line unmarked or done"
ATTEMPT_FELL = "the attempt number fell within one revision"
RETRY_PAST_LIMIT = "an automatic retry passed the allowed number of attempts"
NEXT_WHILE_LIVE = "a later attempt while the earlier run could still start"
LATE_CHANGED = "a late answer changed something newer"
OLD_TEXT_STARTED = "an older text started"
APPROVED_ON_CONSUMED = "an approval on a line that was already consumed"
NEVER_STARTED = "an eligible line was never executed to done"

_BEFORE_SLOT = ("granted", "replied", "claimed")


def check_state(view: View) -> tuple[str, ...]:
    """Faults that the counts alone show."""
    found: list[str] = []
    own = [r for r in view.runs if not r.copy]
    approved = [r.gid for r in own if r.approved]
    if len(approved) != len(set(approved)):
        found.append(APPROVED_TWICE)
    ran = [r for r in view.runs if r.ran]
    if len(ran) != len({r.gid for r in ran}):
        found.append(STARTED_TWICE_GRANT)
    if len(ran) != len({(r.rev, r.att) for r in ran}):
        found.append(STARTED_TWICE_ATTEMPT)
    if any(not r.approved for r in ran):
        found.append(STARTED_UNAPPROVED)
    if any(r.rcpt == "none" for r in ran) and (not view.mark or view.phase == "done"):
        found.append(UNRESOLVED_DROPPED)
    return tuple(found)


def check_step(
    before: View, action: str, acted_gid: int, after: View
) -> tuple[str, ...]:
    """Faults that one step shows. ``acted_gid`` is the grant the step speaks of."""
    found: list[str] = []
    changed = before[:6] != after[:6]
    if after.rev == before.rev and after.att < before.att:
        found.append(ATTEMPT_FELL)
    if action == "settle":
        if after.att > before.att and after.att > after.allowed:
            found.append(RETRY_PAST_LIMIT)
        if changed and acted_gid != before.mark:
            found.append(LATE_CHANGED)
    if after.rev == before.rev and after.att > before.att:
        for run in before.runs:
            if run.rev != before.rev or run.att != before.att:
                continue
            over = run.st in ("sent", "dead", "refused", "done") or (
                # revoked, or taken by another delivery of the same grant
                run.st in _BEFORE_SLOT and run.slot != "free"
            )
            if not over:
                found.append(NEXT_WHILE_LIVE)
    if action == "exec":
        for run in after.runs:
            if run.gid == acted_gid and run.ran and run.rev < before.rev:
                found.append(OLD_TEXT_STARTED)
    if action == "consume" and before.consumed and not _refused(before, after):
        found.append(APPROVED_ON_CONSUMED)
    return tuple(found) + check_state(after)


def _refused(before: View, after: View) -> bool:
    return sum(r.approved for r in after.runs) == sum(r.approved for r in before.runs)


# ---- the model's own states, seen the same way -------------------------------
_PHASE = {"released": "open", "refused": "in_review"}


def view_of_model(m: qm.State, cfg: qm.Settings) -> View:
    r = m.row
    runs = tuple(
        Run(
            gid=s.gid,
            rev=s.dig.rev,
            att=s.att,
            approved=s.yes,
            ran=s.ran,
            rcpt=s.rcpt,
            st=s.st,
            slot=m.slot[s.gid - 1],
            copy=False,
        )
        for s in m.sends
        if s.road != "none"
    )
    return View(
        phase=_PHASE.get(r.st, r.st),
        rev=r.asg.rev,
        att=r.att,
        allowed=cfg.max_att,
        mark=r.mark.num if r.mark.on else 0,
        consumed=r.grant != 0,
        runs=runs,
    )


def judge_model(
    cfg: qm.Settings, *, stop_at_first: bool = False, max_states: int | None = None
) -> tuple[int, int, dict[str, int]]:
    """Run the judge over every state and step the model permits.

    Answers (distinct states, steps judged, count of each fault named). A search
    that dedups states covers every path: what a run did stays in its record.
    """
    start = qm.initial(cfg)
    seen = {start}
    todo = [start]
    steps = 0
    faults: dict[str, int] = {}
    while todo and (max_states is None or len(seen) < max_states):
        m = todo.pop()
        view = view_of_model(m, cfg)
        for action, arg, nxt in qm.successors(m, cfg):
            steps += 1
            if action in ("consume", "exec", "settle"):
                gid = m.sends[arg % len(m.sends)].num
            else:
                gid = 0
            for name in check_step(view, action, gid, view_of_model(nxt, cfg)):
                faults[name] = faults.get(name, 0) + 1
            if faults and stop_at_first:
                return len(seen), steps, faults
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return len(seen), steps, faults
