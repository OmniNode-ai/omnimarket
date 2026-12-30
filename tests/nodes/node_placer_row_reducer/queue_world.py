# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Everything outside the queue reducer, one step of the model at a time.

A world holds the stored line, the two placers, the launches, the target's slots
and the readings in hand. A step is either something that happens outside the
reducer, or one event sent to the real handler. For an event the stored line
changes only through the write intent the handler returned, and only when all
three of its predicates match the stored line; every other intent drives the
world by the identity it carries. The storage is SIMULATED: that a consume and a
settlement commit only while the lease is live at the write is a condition of
this stand-in and is not shown for any real store.

No time passes and nothing is read from a clock. Every event is synthetic.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, NamedTuple

from omnimarket.nodes.node_placer_row_reducer.handlers.handler_placer_row_reducer import (
    HandlerPlacerRowReducer,
)
from omnimarket.nodes.node_placer_row_reducer.models.model_placer_row import (
    EventKind,
    IntentKind,
    ModelPlacerRowDecision,
    ModelPlacerRowRequest,
    PlacerRow,
    PlacerRowEvent,
    Reason,
)
from tests.nodes.node_placer_row_reducer import queue_judge as judge

LINE = "synthetic-line-1"
VERSION = "version-as-read"
AT = datetime(2030, 1, 1, tzinfo=UTC)
NAMES = ("p1", "p2")
VERDICTS = ("complete", "refuse", "withdraw", "replace", "reopen")

BAD_APPROVAL_UNCHANGED = "an approval that does not change the line"
BAD_APPROVAL_LEASE = "an approval proposed on an ended lease"
BAD_WRITE = "a changed line without its write intent, or with wrong predicates"
BAD_IDENTITY = "an approval for a foreign identity"
NEVER_SETTLED = "a stored receipt of the standing mark could never be applied"


@dataclass(frozen=True)
class Bounds:
    """The model parameters of one search, and the switches of its controls."""

    max_gen: int = 2
    max_send: int = 2
    max_launch: int = 2
    max_edit: int = 1
    max_att: int = 1
    max_mom: int = 1
    lapses: bool = True
    deaths: bool = False
    edits: bool = False
    dups: bool = False
    redeliver: bool = False
    lost: bool = False
    audit: bool = False
    verdicts: bool = False
    aging: bool = False
    # offer requests that carry a foreign assignment digest or lease generation
    foreign: bool = False
    # a reopen that follows an audited exit is left out of the search
    no_reopen_after_exit: bool = False
    # controls of the stand-in world itself
    version_check: bool = True
    slot_exclusion: bool = True


class Placer(NamedTuple):
    pc: str
    gen: int
    own: tuple[int, int, int, str, int] | None  # att, gen, rev, text, num


class Launch(NamedTuple):
    by: str
    att: int
    gen: int
    rev: int
    text: str
    num: int
    st: str
    yes: bool
    ran: bool
    evid: bool
    rcpt: str
    copy: bool


class Pending(NamedTuple):
    """One proposal read from the line and not yet written."""

    name: str
    arg: int
    event: PlacerRowEvent
    read: PlacerRow
    stale: bool


class World(NamedTuple):
    row: PlacerRow
    lapsed: bool
    mom: int
    pl: tuple[Placer, Placer]
    sends: tuple[Launch, ...]
    slot: tuple[str, ...]
    aged: bool
    vr: tuple[int, int]
    rd: int
    audited: int
    dups: int
    redelivered: int
    pending: Pending | None


class Step(NamedTuple):
    """What one step did: the new world, the faults it showed and what was sent."""

    world: World
    faults: tuple[str, ...]
    request: ModelPlacerRowRequest | None
    decision: ModelPlacerRowDecision | None


Action = tuple[str, int]


def initial_row(allowed: int) -> PlacerRow:
    return PlacerRow.model_validate(
        {
            "line_key": LINE,
            "phase": "open",
            "holder": None,
            "lease_number": 0,
            "accepted": {"number": 1, "digest": "a"},
            "pending": None,
            "send_number": 0,
            "attempt": 1,
            "attempts_allowed": allowed,
            "assignment": None,
            "consumed": False,
            "start_seen": None,
            "hold": None,
        }
    )


class Queue:
    """The stand-in world around one reducer."""

    def __init__(self, bounds: Bounds, reducer: Any = None) -> None:
        self.bounds = bounds
        self.reducer = reducer if reducer is not None else HandlerPlacerRowReducer()
        self._decisions: dict[
            tuple[PlacerRow, PlacerRowEvent], ModelPlacerRowDecision
        ] = {}

    def initial(self) -> World:
        idle = Placer("idle", 0, None)
        b = self.bounds
        return World(
            row=initial_row(b.max_att),
            lapsed=False,
            mom=0,
            pl=(idle, idle),
            sends=(),
            slot=("free",) * b.max_send,
            aged=False,
            vr=(0, 0),
            rd=0,
            audited=0,
            dups=0,
            redelivered=0,
            pending=None,
        )

    def decide(self, row: PlacerRow, event: PlacerRowEvent) -> ModelPlacerRowDecision:
        key = (row, event)
        found = self._decisions.get(key)
        if found is None:
            found = self.reducer.handle(
                ModelPlacerRowRequest(row=row, row_version=VERSION, event=event)
            )
            self._decisions[key] = found
        return found

    # ---- what can happen next -------------------------------------------------
    def actions(self, w: World) -> Iterator[Action]:
        b = self.bounds
        row = w.row
        a = row.assignment
        for i in range(2):
            pc = w.pl[i].pc
            if row.lease_number < b.max_gen:
                yield "lease", i
                for j, s in enumerate(w.sends):
                    if s.rcpt in ("ok", "failed", "refused"):
                        yield "lease_review", i + 2 * j
            if pc == "idle":
                continue
            if w.lapsed:
                yield "renew", i
            if (
                pc in ("leased", "sent")
                and row.send_number < b.max_send
                and len(w.sends) < b.max_launch
            ):
                yield "mark", i
            if pc == "marked" and len(w.sends) < b.max_launch:
                yield "send", i
            if (w.lapsed or w.mom < b.max_mom) and row.lease_number < b.max_gen:
                yield "hand_back", i
            if pc != "marked":
                yield "release", i
                # a target whose receipt is stored is never "read and absent"
                if a is None or not any(
                    s.num == a.send_number and s.rcpt in ("ok", "failed", "refused")
                    for s in w.sends
                ):
                    yield "read_absent", i
                for j, s in enumerate(w.sends):
                    if s.rcpt in ("ok", "failed", "refused"):
                        yield "settle", i + 2 * j
        if row.consumed and a is not None:
            for i in range(2):
                yield "revoke", i
        if (w.aged and row.consumed) or (w.lapsed and row.holder is not None):
            yield "pass", 0
        if b.aging and row.consumed and not w.aged:
            yield "age", 0
        if row.phase.value == "in_review":
            yield "reset", 0
        if (
            b.lapses
            and row.holder is not None
            and not w.lapsed
            and row.lease_number < b.max_gen
            and w.mom < b.max_mom
        ):
            yield "lapse", 0
        if b.edits and self._latest(row)[0] < b.max_edit + 1:
            yield "reassign", 0
            yield "reassign", 1
        if b.audit:
            if (
                row.consumed
                and a is not None
                and w.rd == 0
                and not any(
                    s.num == a.send_number
                    and s.st not in ("sent", "dead", "refused", "done")
                    for s in w.sends
                )
            ):
                yield "audit_read", 0
            if w.rd:
                yield "audit_exit", 0
        if b.verdicts:
            if w.vr == (0, 0):
                yield "verdict_read", 0
            else:
                for k, kind in enumerate(VERDICTS):
                    if kind == "reopen" and b.no_reopen_after_exit and w.audited:
                        continue
                    yield "verdict", k
        for j, s in enumerate(w.sends):
            yield from self._launch_actions(w, j, s)
        if w.pending is not None:
            yield "commit", 0

    def _launch_actions(self, w: World, j: int, s: Launch) -> Iterator[Action]:
        b = self.bounds
        if b.dups and not w.dups and len(w.sends) < b.max_launch:
            yield "duplicate", j
        if (
            b.redeliver
            and not w.redelivered
            and s.yes
            and s.st != "dead"
            and not s.copy
            and len(w.sends) <= b.max_launch
        ):
            yield "redeliver", j
        if s.st == "sent":
            yield "consume", j
            if b.lost:
                yield "consume_lost", j
            if b.foreign:
                yield "consume_foreign", 2 * j
                yield "consume_foreign", 2 * j + 1
        elif s.st == "granted":
            yield "reply", j
        elif s.st == "replied":
            yield "claim", j
        elif s.st == "claimed":
            yield "take_slot", j
            if w.slot[s.num - 1] == "free":
                yield "refuse_start", j
        elif s.st == "slotted":
            yield "exec", j
            yield "wrapper", j
        elif s.st == "running":
            yield ("seen", j) if not s.evid else ("end", j)
        elif s.st == "ended":
            yield "receipt_ok", j
            yield "receipt_failed", j
        if (
            s.evid
            and w.row.assignment is not None
            and s.num == w.row.assignment.send_number
        ):
            yield "report_seen", j
        if b.deaths and s.st not in ("dead", "refused", "done"):
            yield "die", j

    # ---- one step ---------------------------------------------------------------
    def apply(self, w: World, action: Action, *, hold: bool = False) -> Step | None:
        """Take one step; None when the world cannot. ``hold`` reads the line and
        keeps the decision back, to be written by a later ``commit``."""
        name, arg = action
        if name == "commit":
            return self._commit(w)
        outside = self._outside(w, name, arg)
        if outside is not None:
            return outside
        event = self._event(w, name, arg)
        if event is None:
            return None
        if hold:
            if w.pending is not None:
                return None
            proposal = Pending(name, arg, event, w.row, False)
            return Step(w._replace(pending=proposal), (), None, None)
        return self._write(w, name, arg, event, w.row, stale=False)

    def _commit(self, w: World) -> Step | None:
        p = w.pending
        if p is None:
            return None
        return self._write(
            w._replace(pending=None), p.name, p.arg, p.event, p.read, stale=p.stale
        )

    def _outside(self, w: World, name: str, arg: int) -> Step | None:
        """Steps the reducer does not hear of."""
        same = Step(w, (), None, None)

        def done(world: World, faults: tuple[str, ...] = ()) -> Step:
            return Step(world, faults, None, None)

        if name == "lapse":
            if w.row.holder is None or w.lapsed:
                return None
            return done(w._replace(lapsed=True, mom=w.mom + 1))
        if name == "age":
            return done(w._replace(aged=True))
        if name == "verdict_read":
            return done(w._replace(vr=(self._latest(w.row)[0], w.row.send_number)))
        if name == "audit_read":
            a = w.row.assignment
            return None if a is None else done(w._replace(rd=a.send_number))
        if name == "send":
            own = w.pl[arg].own
            if own is None:
                return None
            att, gen, rev, text, num = own
            launch = Launch(
                NAMES[arg], att, gen, rev, text, num, "sent", False, False, False,
                "none", False,
            )  # fmt: skip
            pl = self._set(w.pl, arg, Placer("sent", w.pl[arg].gen, None))
            return done(w._replace(sends=(*w.sends, launch), pl=pl))
        if name not in LAUNCH_STEPS:
            return None
        if arg >= len(w.sends):
            return same
        s = w.sends[arg]

        def to(st: str, **change: object) -> World:
            return w._replace(
                sends=self._set(w.sends, arg, s._replace(st=st, **change))
            )

        if name == "duplicate":
            copy = s._replace(
                st="sent", yes=False, ran=False, evid=False, rcpt="none", copy=False
            )
            return done(w._replace(sends=(*w.sends, copy), dups=w.dups + 1))
        if name == "redeliver" and s.yes:
            again = s._replace(
                st="granted", ran=False, evid=False, rcpt="none", copy=True
            )
            return done(
                w._replace(sends=(*w.sends, again), redelivered=w.redelivered + 1)
            )
        if name == "reply" and s.st == "granted":
            return done(to("replied"))
        if name == "claim" and s.st == "replied":
            return done(to("claimed"))
        if name == "take_slot" and s.st == "claimed":
            free = w.slot[s.num - 1] == "free"
            if free or not self.bounds.slot_exclusion:
                world = to("slotted")
                return done(world._replace(slot=self._set(w.slot, s.num - 1, "exec")))
            return done(to("refused"))
        if name == "refuse_start" and s.st == "claimed":
            world = to("refused", rcpt="refused")
            return done(world._replace(slot=self._set(w.slot, s.num - 1, "revoked")))
        if name == "exec" and s.st == "slotted":
            world = to("running", ran=True)
            before = self.view(w)
            return done(
                world, judge.check_step(before, "exec", s.num, self.view(world))
            )
        if name == "seen" and s.st == "running":
            return done(to("running", evid=True))
        if name == "end" and s.st == "running":
            return done(to("ended"))
        if name in ("receipt_ok", "receipt_failed") and s.st == "ended":
            return done(to("done", rcpt="ok" if name == "receipt_ok" else "failed"))
        if name == "die":
            world = to("dead")
            return done(world, judge.check_state(self.view(world)))
        return same

    def _event(self, w: World, name: str, arg: int) -> PlacerRowEvent | None:
        """The event this step sends, built from what the sender itself holds."""
        row = w.row
        a = row.assignment
        lease = "live" if row.holder is not None and not w.lapsed else "ended"
        slot = "free"
        if a is not None:
            slot = _SLOT[w.slot[a.send_number - 1]]

        def event(kind: EventKind, **fields: object) -> PlacerRowEvent:
            return PlacerRowEvent.model_validate({"kind": kind, "at": AT} | fields)

        def run(s: Launch) -> dict[str, object]:
            return {
                "line_key": LINE,
                "grant_id": f"g{s.num}",
                "send_number": s.num,
                "attempt": s.att,
                "revision": s.rev,
                "lease_number": s.gen,
                "text_digest": s.text,
                "assignment_digest": f"d{s.num}",
            }

        def outcome_and_slot(s: Launch) -> dict[str, object]:
            return {"outcome": s.rcpt, "slot": _SLOT[w.slot[s.num - 1]]}

        if name == "lease":
            return event(
                EventKind.LEASE_ASKED, holder=NAMES[arg], lease=lease, slot=slot
            )
        if name == "lease_review":
            s = w.sends[arg // 2]
            return event(
                EventKind.REVIEW_LEASE_ASKED,
                provenance="target_receipt",
                holder=NAMES[arg % 2],
                lease=lease,
                run=run(s),
                **outcome_and_slot(s),
            )
        if name in ("renew", "hand_back", "release", "read_absent", "mark"):
            who = {"holder": NAMES[arg], "lease_number": w.pl[arg].gen}
            if name == "renew":
                return event(EventKind.LEASE_RENEWED, **who)
            if name == "hand_back":
                return event(EventKind.HANDED_BACK, **who)
            if name == "release":
                return event(EventKind.RELEASE_ASKED, slot=slot, **who)
            if name == "read_absent":
                return event(EventKind.READ_ABSENT, provenance="target_reading", **who)
            num = row.send_number + 1
            return event(
                EventKind.MARKED, grant_id=f"g{num}", assignment_digest=f"d{num}", **who
            )
        if name in ("consume", "consume_lost", "consume_foreign"):
            j = arg // 2 if name == "consume_foreign" else arg
            if j >= len(w.sends) or w.sends[j].st != "sent":
                return None
            s = w.sends[j]
            identity = run(s)
            if name == "consume_foreign":
                if arg % 2:
                    identity["lease_number"] = s.gen + 1
                else:
                    identity["assignment_digest"] = "foreign"
            return event(
                EventKind.CONSUME_ASKED, holder=s.by, lease=lease, run=identity
            )
        if name == "settle":
            s = w.sends[arg // 2]
            return event(
                EventKind.RECEIPT_READ,
                provenance="target_receipt",
                holder=NAMES[arg % 2],
                lease_number=w.pl[arg % 2].gen,
                lease=lease,
                run=run(s),
                **outcome_and_slot(s),
            )
        if name == "report_seen":
            return event(
                EventKind.SEEN_RUNNING,
                provenance="target_reading",
                run=run(w.sends[arg]),
            )
        if name == "wrapper":
            return event(
                EventKind.WRAPPER_ANSWERED,
                provenance="wrapper_answer",
                run=run(w.sends[arg]),
            )
        if name == "revoke":
            return event(EventKind.REVOCATION_DUE, cause="successor", lease=lease)
        if name == "pass":
            if w.aged and row.consumed:
                return event(EventKind.REVOCATION_DUE, cause="longest_age", lease=lease)
            if row.holder is None:
                return None
            return event(
                EventKind.LEASE_LAPSED,
                holder=row.holder,
                lease_number=row.lease_number,
            )
        if name == "reset":
            return event(EventKind.RESET_ASKED, slot=slot)
        if name == "reassign":
            return event(
                EventKind.TEXT_ACCEPTED,
                text={"number": self._latest(row)[0] + 1, "digest": "ab"[arg]},
            )
        if name == "audit_exit":
            old = next(s for s in w.sends if s.num == w.rd)
            reading = slot if row.consumed else _SLOT[w.slot[w.rd - 1]]
            return event(
                EventKind.AUDITED_EXIT,
                provenance="target_reading",
                run=run(old),
                slot=reading,
                no_process=True,
            )
        if name == "verdict":
            rev, sno = w.vr
            kind = VERDICTS[arg]
            text = None
            if kind == "replace":
                if rev >= self.bounds.max_edit + 1:
                    text = {"number": rev, "digest": "a"}
                else:
                    other = "b" if self._latest(row)[1] == "a" else "a"
                    text = {"number": rev + 1, "digest": other}
            return event(
                EventKind.VERDICT,
                verdict=kind,
                read_revision=rev,
                read_send_number=sno,
                text=text,
            )
        return None

    def _write(
        self,
        w: World,
        name: str,
        arg: int,
        event: PlacerRowEvent,
        read: PlacerRow,
        *,
        stale: bool,
    ) -> Step:
        """Ask the reducer, then let the simulated store and target act."""
        request = ModelPlacerRowRequest(row=read, row_version=VERSION, event=event)
        decision = self.decide(read, event)
        applied = decision.reason is Reason.APPLIED
        stored = w.row
        faults: list[str] = []
        writes = [i for i in decision.intents if i.kind is IntentKind.WRITE_ROW]
        sound = len(writes) == 1 and (
            writes[0].row_version,
            writes[0].accepted_number,
            writes[0].send_number,
        ) == (VERSION, read.accepted.number, read.send_number)
        consume = name in ("consume", "consume_lost", "consume_foreign")
        if applied and decision.row != read and not sound:
            faults.append(BAD_WRITE)
        if name == "consume_foreign" and applied:
            faults.append(BAD_IDENTITY)
        if consume and applied:
            if read.consumed:
                faults.append(judge.APPROVED_ON_CONSUMED)
            if decision.row == read:
                faults.append(BAD_APPROVAL_UNCHANGED)
            if event.lease is not None and event.lease.value == "ended":
                faults.append(BAD_APPROVAL_LEASE)

        leased_write = consume or name == "settle"
        committed = False
        if applied and writes:
            intent = writes[0]
            matches = not self.bounds.version_check or (
                not stale
                and intent.row_version == VERSION
                and intent.accepted_number == stored.accepted.number
                and intent.send_number == stored.send_number
            )
            committed = matches and not (leased_write and w.lapsed)

        before = self.view(w)
        world = w
        if committed:
            world = world._replace(row=decision.row)
            if world.pending is not None:
                world = world._replace(pending=world.pending._replace(stale=True))
        if applied:
            for intent in decision.intents:
                if intent.kind is IntentKind.REVOKE_SLOT and intent.grant_id:
                    num = int(intent.grant_id.removeprefix("g"))
                    if 0 < num <= len(world.slot) and world.slot[num - 1] == "free":
                        world = world._replace(
                            slot=self._set(world.slot, num - 1, "revoked")
                        )
        # one slot at the target for every send number the line has given out
        missing = world.row.send_number - len(world.slot)
        if missing > 0:
            world = world._replace(slot=world.slot + ("free",) * missing)
        world, acted = self._after(world, w, name, arg, committed, decision)
        if committed and world.row.assignment is None:
            world = world._replace(aged=False)
        step_name = "consume" if consume else name
        if consume and not committed:
            step_name = "denied"
        faults += judge.check_step(before, step_name, acted, self.view(world))
        return Step(world, tuple(dict.fromkeys(faults)), request, decision)

    def _after(
        self,
        world: World,
        w: World,
        name: str,
        arg: int,
        committed: bool,
        decision: ModelPlacerRowDecision,
    ) -> tuple[World, int]:
        """What the sender and the store do with the answer."""
        acted = 0
        if name == "consume_foreign":
            # the foreign request is not the launch's own: the launch still waits
            return world, world.sends[arg // 2].num
        if name in ("consume", "consume_lost"):
            s = world.sends[arg]
            acted = s.num
            if committed:
                s = s._replace(st="dead" if name == "consume_lost" else "granted")
                s = s._replace(yes=True)
                world = world._replace(aged=False)
            else:
                s = s._replace(st="refused")
            return world._replace(sends=self._set(world.sends, arg, s)), acted
        if name == "settle":
            acted = w.sends[arg // 2].num
            return world, acted
        if name == "renew":
            if decision.reason is Reason.NO_CHANGE:
                return world._replace(lapsed=False), acted
            return world, acted
        if name == "verdict":
            kind = VERDICTS[arg]
            world = world._replace(vr=(0, 0))
            if committed and kind in ("withdraw", "reopen"):
                world = world._replace(lapsed=False)
            return world, acted
        if not committed:
            return world, acted
        if name in ("lease", "lease_review"):
            i = arg % 2
            pl = self._set(world.pl, i, Placer("leased", world.row.lease_number, None))
            return world._replace(pl=pl, lapsed=False), acted
        if name == "mark":
            a = world.row.assignment
            if a is None:
                return world, acted
            own = (
                a.attempt,
                a.lease_number,
                a.revision,
                a.text_digest,
                a.send_number,
            )
            pl = self._set(world.pl, arg, Placer("marked", world.pl[arg].gen, own))
            return world._replace(pl=pl, aged=False), acted
        if name == "hand_back":
            mom = w.mom if w.lapsed else w.mom + 1
            return world._replace(lapsed=True, mom=mom), acted
        if name == "audit_exit":
            sends = tuple(
                s._replace(rcpt="audit") if s.num == w.rd and s.rcpt == "none" else s
                for s in world.sends
            )
            return world._replace(
                sends=sends, rd=0, audited=world.audited + 1, lapsed=False, aged=False
            ), acted
        return world, acted

    # ---- reading ----------------------------------------------------------------
    @staticmethod
    def _set(items: tuple[Any, ...], i: int, value: Any) -> tuple[Any, ...]:
        return (*items[:i], value, *items[i + 1 :])

    @staticmethod
    def _latest(row: PlacerRow) -> tuple[int, str]:
        text = row.pending or row.accepted
        return text.number, text.digest

    def view(self, w: World) -> judge.View:
        row = w.row
        a = row.assignment
        return judge.View(
            phase=row.phase.value,
            rev=row.accepted.number,
            att=row.attempt,
            allowed=row.attempts_allowed,
            mark=a.send_number if a is not None else 0,
            consumed=row.consumed,
            runs=tuple(
                judge.Run(
                    gid=s.num,
                    rev=s.rev,
                    att=s.att,
                    approved=s.yes,
                    ran=s.ran,
                    rcpt=s.rcpt,
                    st=s.st,
                    slot=w.slot[s.num - 1],
                    copy=s.copy,
                )
                for s in w.sends
            ),
        )

    def stored_receipt(self, w: World) -> int | None:
        """The launch whose stored receipt names the standing mark and must settle."""
        row = w.row
        a = row.assignment
        if (
            a is None
            or not row.consumed
            or row.phase.value
            not in (
                "leased",
                "in_review",
            )
        ):
            return None
        for j, s in enumerate(w.sends):
            if s.num != a.send_number or s.rcpt not in ("ok", "failed", "refused"):
                continue
            wanted = "revoked" if s.rcpt == "refused" else "exec"
            if w.slot[s.num - 1] != wanted:
                continue
            spent = s.rcpt == "failed" and row.attempt >= row.attempts_allowed
            if spent and row.pending is None:
                continue
            if s.att == a.attempt and s.rev == a.revision and s.gen == a.lease_number:
                return j
        return None

    def settlement(self, w: World, j: int) -> tuple[bool, list[Action]]:
        """A new holder applies the stored receipt; (applied, the steps)."""
        free = Queue(replace(self.bounds, max_gen=99, max_mom=99), self.reducer)
        free._decisions = self._decisions
        w = w._replace(pending=None)
        steps: list[Action] = []

        def go(action: Action) -> bool:
            nonlocal w
            step = free.apply(w, action)
            if step is None:
                return False
            w = step.world
            steps.append(action)
            return step.decision is None or step.decision.reason is Reason.APPLIED

        i = 1 if w.row.holder == NAMES[0] else 0
        if w.row.holder is not None and not w.lapsed:
            go(("lapse", 0))
        go(("report_seen", j))
        before = w.row
        if w.row.phase.value == "in_review":
            leased = go(("lease_review", i + 2 * j))
        else:
            leased = go(("lease", i))
        if not leased:
            return False, steps
        ok = go(("settle", i + 2 * j)) and w.row != before
        return ok, steps

    # ---- the continuation that is completed on purpose ---------------------------
    def eligible(self, w: World) -> bool:
        """The line waits for a start and nothing bars one."""
        row = w.row
        if row.phase.value not in ("open", "leased"):
            return False
        a = row.assignment
        if row.consumed and (a is None or w.slot[a.send_number - 1] == "exec"):
            return False
        return row.attempt <= row.attempts_allowed

    def completion(self, w: World) -> tuple[bool, list[Action]]:
        """Drive an eligible line to done with no fault; (reached, the steps)."""
        free = Queue(
            replace(self.bounds, max_gen=99, max_send=99, max_launch=99, max_mom=99),
            self.reducer,
        )
        free._decisions = self._decisions
        w = w._replace(pending=None, aged=False)
        steps: list[Action] = []
        ran = sum(s.ran for s in w.sends)

        def go(action: Action) -> bool:
            nonlocal w
            step = free.apply(w, action)
            if step is None:
                return False
            if step.decision is not None and step.decision.reason is not Reason.APPLIED:
                return False
            w = step.world
            steps.append(action)
            return True

        i = 1 if w.row.holder == NAMES[0] else 0
        if w.row.holder is not None and not w.lapsed:
            go(("lapse", 0))
        a = w.row.assignment
        if w.row.consumed and a is not None and w.slot[a.send_number - 1] == "free":
            go(("revoke", i))
        if not go(("lease", i)):
            return False, steps
        if w.row.assignment is not None and not go(("release", i)):
            return False, steps
        if not (go(("mark", i)) and go(("send", i))):
            return False, steps
        j = len(w.sends) - 1
        for name in ("consume", "reply", "claim", "take_slot", "exec", "seen"):
            if not go((name, j)):
                return False, steps
        go(("report_seen", j))
        for name in ("end", "receipt_ok"):
            if not go((name, j)):
                return False, steps
        if not go(("settle", i + 2 * j)):
            return False, steps
        ok = w.row.phase.value == "done" and sum(s.ran for s in w.sends) == ran + 1
        return ok, steps


_SLOT = {"free": "free", "exec": "taken", "revoked": "revoked"}
LAUNCH_STEPS = frozenset(
    {
        "duplicate",
        "redeliver",
        "reply",
        "claim",
        "take_slot",
        "refuse_start",
        "exec",
        "seen",
        "end",
        "receipt_ok",
        "receipt_failed",
        "die",
    }
)
