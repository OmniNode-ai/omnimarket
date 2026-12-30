# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Does every history of the stand-in world project onto a path of the model?

The world and the model's program walk side by side. After each step of the
world, the parts both of them hold are compared: the model must allow a step of
the same name that leads to the same picture, or the picture must be unchanged
(a refused request, a second delivery, a report the model does not tell apart).
"""

from __future__ import annotations

from typing import NamedTuple

from tests.nodes.node_placer_row_reducer import queue_model as qm
from tests.nodes.node_placer_row_reducer import queue_world as qw

_PHASE = {"released": "open", "refused": "in_review"}
_SLOT = {"free": "free", "exec": "exec", "revoked": "revoked"}


class Departure(NamedTuple):
    action: qw.Action
    history: tuple[qw.Action, ...]
    world: tuple[object, ...]
    model: tuple[object, ...]


def model_settings(b: qw.Bounds) -> qm.Settings:
    return qm.Settings(
        max_gen=b.max_gen,
        max_send=b.max_send,
        max_launch=b.max_launch,
        max_edit=b.max_edit,
        max_att=b.max_att,
        max_mom=b.max_mom,
        lapses=b.lapses,
        deaths=b.deaths,
        edits=b.edits,
        dups=b.dups,
        audit=b.audit,
        verdicts=b.verdicts,
    )


def picture_of_model(m: qm.State) -> tuple[object, ...]:
    r = m.row
    return (
        _PHASE.get(r.st, r.st),
        None if r.holder == qm.NO_OWNER else r.holder,
        r.lapsed_at != 0,
        r.gen,
        (r.asg.rev, r.asg.text),
        (r.pend.rev, r.pend.text) if r.pend.rev else None,
        r.att,
        r.sno,
        r.mark.num if r.mark.on else 0,
        r.grant != 0,
        tuple((p.pc, p.gen if p.pc != "idle" else 0) for p in m.pl),
        tuple(
            (s.by, s.att, s.gen, s.dig.rev, s.num, s.st, s.yes, s.ran, s.rcpt)
            for s in m.sends
            if s.road != "none"
        ),
        m.slot,
    )


# how far a delivery of one start message has come
_RANK = ("refused", "dead", "sent", "granted", "replied", "claimed", "slotted", "running",
         "ended", "done")  # fmt: skip


def _launches(w: qw.World) -> list[qw.Launch]:
    """One launch per start message: its furthest delivery stands for it."""
    out = []
    for s in w.sends:
        if s.copy:
            continue
        again = [c for c in w.sends if c.copy and c.num == s.num] if s.yes else []
        refusals = [
            d
            for d in (s, *again)
            if again and d.st == "refused" and w.slot[s.num - 1] == "revoked"
        ]
        if refusals:
            # the target revoked the slot: no delivery of this message can start
            out.append(max(refusals, key=lambda d: d.rcpt == "refused"))
        else:
            furthest = max((s, *again), key=lambda d: _RANK.index(d.st))
            out.append(furthest)
    return out


def picture_of_world(w: qw.World) -> tuple[object, ...]:
    r = w.row
    a = r.assignment
    return (
        r.phase.value,
        r.holder,
        w.lapsed,
        r.lease_number,
        (r.accepted.number, r.accepted.digest),
        (r.pending.number, r.pending.digest) if r.pending else None,
        r.attempt,
        r.send_number,
        a.send_number if a else 0,
        r.consumed,
        tuple((p.pc, p.gen if p.pc != "idle" else 0) for p in w.pl),
        tuple(
            (s.by, s.att, s.gen, s.rev, s.num, s.st, s.yes, s.ran, s.rcpt)
            for s in _launches(w)
        ),
        w.slot,
    )


def _model_names(w: qw.World, action: qw.Action, cfg: qm.Settings) -> set[qw.Action]:
    """The model's steps that this step of the world stands for."""
    name, arg = action
    index = [j for j, s in enumerate(w.sends) if not s.copy]

    def own(j: int) -> int:
        s = w.sends[j]
        if s.copy:
            j = next(k for k, o in enumerate(w.sends) if not o.copy and o.yes
                     and o.num == s.num)  # fmt: skip
        return index.index(j)

    if name in ("consume", "consume_lost"):
        return {("consume", own(arg)), ("deny", own(arg))}
    if name == "settle":
        return {("settle", (arg % 2) * cfg.max_launch + own(arg // 2))}
    if name == "lease_review":
        return {("lease_review", arg % 2)}
    if name == "reassign":
        return {("reassign", arg)}
    if name == "verdict":
        return {(f"verdict_{qw.VERDICTS[arg]}", arg)}
    if name in qw.LAUNCH_STEPS:
        return {(name, own(arg))}
    return {(name, arg)}


def walk(
    queue: qw.Queue, *, budget_states: int | None = None
) -> tuple[int, int, int, Departure | None]:
    """(pairs met, steps matched by a model step, steps with no picture change,
    first departure)."""
    cfg = model_settings(queue.bounds)
    start = (qm.initial(cfg), queue.initial())
    parents: dict[object, tuple[object, qw.Action] | None] = {start: None}
    todo = [start]
    matched = unchanged = 0
    while todo and (budget_states is None or len(parents) < budget_states):
        following = []
        for pair in todo:
            model, world = pair
            moves = list(qm.successors(model, cfg))
            before = picture_of_world(world)
            for action in queue.actions(world):
                step = queue.apply(world, action)
                if step is None:
                    continue
                after = picture_of_world(step.world)
                names = _model_names(world, action, cfg)
                nexts = [n for a, k, n in moves if (a, k) in names]
                if action[0] == "consume_lost":
                    # the approval is written and the launcher never hears it
                    nexts += [
                        n2
                        for n in nexts
                        for a2, _, n2 in qm.successors(n, qm.replace_deaths(cfg))
                        if a2 == "die"
                    ]
                hit = next((n for n in nexts if picture_of_model(n) == after), None)
                if hit is not None:
                    matched += 1
                    new = (hit, step.world)
                elif after == before:
                    unchanged += 1
                    new = (model, step.world)
                else:
                    history = [action]
                    at = parents[pair]
                    while at is not None:
                        history.append(at[1])
                        at = parents[at[0]]
                    return (
                        len(parents),
                        matched,
                        unchanged,
                        Departure(
                            action,
                            tuple(reversed(history)),
                            after,
                            picture_of_model(model),
                        ),
                    )
                if new not in parents:
                    parents[new] = (pair, action)
                    following.append(new)
        todo = following
    return len(parents), matched, unchanged, None
