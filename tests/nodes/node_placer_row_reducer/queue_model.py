# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue line model's next-state relation, written out as a program.

A hand translation of ``docs/formal/placer_queue_grant/PlacerQueueGrant.tla`` for
the design settings of the recorded cases. CI has no model checker, so the
translation is held to it another way: a search over this program must find
exactly the number of states, generated and distinct, that the checker recorded
for the same settings (``RECORDED``). A dropped or changed guard moves a count.

Not translated, because no setting used here turns them on: repairs, rejected
incoming texts, the split pass, and every FAULT knob except ``reopen_number``.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import NamedTuple


@dataclass(frozen=True)
class Settings:
    """The constants of one recorded case that differ between cases."""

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
    outage: bool = False
    audit: bool = False
    verdicts: bool = False
    # "new" is the design; "same" is the model's planted reopen that keeps the number
    reopen_number: str = "new"


# name -> (settings, states generated, distinct states), as recorded by the checker
RECORDED: dict[str, tuple[Settings, int, int]] = {
    "Model_retry": (
        Settings(max_att=2, max_mom=2, edits=True),
        1383550,
        316057,
    ),
    "Model_reopened": (
        Settings(max_gen=3, edits=True),
        614250,
        148347,
    ),
    "Model_exit_reopen": (
        Settings(deaths=True, audit=True, verdicts=True),
        8010909,
        1134836,
    ),
}


class Dig(NamedTuple):
    text: str
    rev: int


class Mark(NamedTuple):
    on: bool
    att: int
    gen: int
    dig: Dig
    num: int


class Own(NamedTuple):
    att: int
    gen: int
    dig: Dig
    num: int


class Row(NamedTuple):
    st: str
    holder: str
    lapsed_at: int
    gen: int
    asg: Dig
    ep: int
    mark: Mark
    sno: int
    att: int
    grant: int
    reported: bool
    since: int
    why: str
    pend: Dig
    over: bool


class Placer(NamedTuple):
    pc: str
    gen: int
    asg: Dig
    own: Own


class Send(NamedTuple):
    by: str
    road: str
    att: int
    gen: int
    dig: Dig
    ep: int
    num: int
    gid: int
    st: str
    yes: bool
    claim: str
    ran: bool
    evid: bool
    rcpt: str
    old: bool


class State(NamedTuple):
    row: Row
    pl: tuple[Placer, Placer]
    sends: tuple[Send, ...]
    slot: tuple[str, ...]
    down: bool
    aged: bool
    mom: int
    fl: int
    sat: int
    dups: int
    txt: Dig
    vr: tuple[int, int]
    audited: int
    rd: int


PLACERS = ("p1", "p2")
NO_OWNER = "none"
DIG0 = Dig("a", 1)
NO_PEND = Dig("a", 0)
NO_OWN = Own(0, 0, DIG0, 0)
NO_MARK = Mark(False, 0, 0, DIG0, 0)
NO_SEND = Send(
    NO_OWNER,
    "none",
    0,
    0,
    DIG0,
    0,
    0,
    0,
    "none",
    False,
    "no",
    False,
    False,
    "none",
    False,
)
IDLE = Placer("idle", 0, DIG0, NO_OWN)
NO_READ = (0, 0)
KINDS = ("complete", "refuse", "withdraw", "replace", "reopen")


def initial(cfg: Settings) -> State:
    return State(
        row=Row(
            "released",
            NO_OWNER,
            0,
            0,
            DIG0,
            0,
            NO_MARK,
            0,
            1,
            0,
            False,
            0,
            "none",
            NO_PEND,
            False,
        ),
        pl=(IDLE, IDLE),
        sends=(NO_SEND,) * cfg.max_launch,
        slot=("free",) * cfg.max_launch,
        down=False,
        aged=False,
        mom=0,
        fl=0,
        sat=0,
        dups=0,
        txt=DIG0,
        vr=NO_READ,
        audited=0,
        rd=0,
    )


# ---- definitions of the model ------------------------------------------------
def lapsed(r: Row) -> bool:
    return r.lapsed_at != 0


def alive(s: Send) -> bool:
    return s.st not in ("none", "dead", "refused", "done")


def latest(r: Row) -> Dig:
    return r.pend if r.pend.rev != 0 else r.asg


def other(t: str) -> str:
    return "b" if t == "a" else "a"


def evidence(m: State, gid: int) -> bool:
    return any(s.road != "none" and s.gid == gid and s.evid for s in m.sends)


def decided(m: State) -> bool:
    g = m.row.grant
    if g == 0:
        return True
    slot = m.slot[g - 1]
    return not m.down and (slot == "revoked" or (slot == "exec" and evidence(m, g)))


def excluded(m: State) -> bool:
    g = m.row.grant
    return g == 0 or (not m.down and m.slot[g - 1] == "revoked")


def stamp(r: Row) -> int:
    if r.grant != 0 and r.lapsed_at != 0 and r.since == 0:
        return r.lapsed_at
    return r.since


def cleared(r: Row) -> Row:
    return r._replace(mark=NO_MARK, grant=0, since=0, why="none")


def promote(r: Row) -> Row:
    if r.pend.rev != 0:
        return r._replace(asg=r.pend, pend=NO_PEND, att=1, ep=r.ep + 1, over=False)
    return r


def drop_mark(r: Row) -> Row:
    return promote(cleared(r))


def old(sends: tuple[Send, ...]) -> tuple[Send, ...]:
    return tuple(s._replace(old=True) if s.road != "none" else s for s in sends)


def review_moment(m: State) -> int:
    return m.row.lapsed_at if m.row.lapsed_at != 0 else m.mom + 1


def names_mark(r: Row, s: Send) -> bool:
    k = r.mark
    return (
        k.on
        and r.grant != 0
        and s.gid == r.grant
        and s.num == k.num
        and s.att == k.att
        and s.dig == k.dig
        and s.gen == k.gen
        and r.asg == k.dig
    )


def on_mark(m: State, s: Send) -> bool:
    if s.road == "none" or s.rcpt == "none" or not names_mark(m.row, s):
        return False
    return m.slot[s.gid - 1] == ("revoked" if s.rcpt == "refused" else "exec")


def can_grant(m: State, s: Send) -> bool:
    r = m.row
    return (
        r.st == "leased"
        and r.mark.on
        and r.holder == s.by
        and r.gen == s.gen
        and r.mark.num == s.num
        and r.att == s.att
        and r.asg == s.dig
        and r.grant == 0
        and not lapsed(r)
    )


def with_pl(m: State, i: int, p: Placer) -> tuple[Placer, Placer]:
    return (p, m.pl[1]) if i == 0 else (m.pl[0], p)


def with_send(m: State, i: int, s: Send) -> tuple[Send, ...]:
    return (*m.sends[:i], s, *m.sends[i + 1 :])


def with_slot(m: State, i: int, v: str) -> tuple[str, ...]:
    return (*m.slot[:i], v, *m.slot[i + 1 :])


# ---- the next-state relation: one item per instance of a disjunct of Next ----
Step = tuple[str, int, State]


def replace_deaths(cfg: Settings) -> Settings:
    """The same case with a process that may die."""
    return replace(cfg, deaths=True)


def checker_count(m: State, cfg: Settings, action: str) -> int:
    """How often the checker counts one successor: once per true side of an "or"
    and once per witness of a "there is" inside an action."""
    r = m.row
    free_twice = 2 if r.holder == NO_OWNER and lapsed(r) else 1
    if action == "lease":
        return free_twice
    if action == "lease_review":
        return free_twice * sum(on_mark(m, s) for s in m.sends)
    if action == "mark":
        return sum(s.road == "none" for s in m.sends)
    if action == "release":
        return (r.mark.gen < r.gen) + (r.mark.dig != r.asg) + (r.pend.rev != 0)
    if action == "settle":
        return 2
    if action == "hand_back":
        return 2 if lapsed(r) and m.mom < cfg.max_mom else 1
    if action == "reassign":
        return 2 if decided(m) else 1
    return 1


def successors(m: State, cfg: Settings) -> Iterator[Step]:
    """Every (action, argument, next state) the model allows, repeats included."""
    yield from _line_steps(m, cfg)
    yield from _verdict_steps(m, cfg)
    for i, p in enumerate(PLACERS):
        yield from _placer_steps(m, cfg, i, p)
    for i in range(len(m.sends)):
        yield from _send_steps(m, cfg, i)


def _line_steps(m: State, cfg: Settings) -> Iterator[Step]:
    r = m.row
    # Lapse
    if (
        cfg.lapses
        and r.holder != NO_OWNER
        and not lapsed(r)
        and r.gen < cfg.max_gen
        and m.mom < cfg.max_mom
    ):
        fl = m.mom + 1 if r.grant != 0 and m.fl == 0 else m.fl
        yield (
            "lapse",
            0,
            m._replace(row=r._replace(lapsed_at=m.mom + 1), mom=m.mom + 1, fl=fl),
        )
    # Reassign
    if cfg.edits and r.st != "done" and latest(r).rev < cfg.max_edit + 1:
        for t in ("a", "b"):
            d = Dig(t, latest(r).rev + 1)
            if r.grant != 0:
                row = r._replace(pend=d)
            else:
                row = r._replace(ep=r.ep + 1, asg=d, pend=NO_PEND)
            yield "reassign", 0 if t == "a" else 1, m._replace(row=row, txt=d)
    # Reset
    if r.st == "refused" and r.mark.on and excluded(m):
        base = r._replace(st="released" if r.holder == NO_OWNER else "leased")
        yield (
            "reset",
            0,
            m._replace(
                row=drop_mark(base), sends=old(m.sends), aged=False, fl=0, sat=0
            ),
        )
    # Pass
    yield "pass", 0, _pass(m)
    # Age
    if r.grant != 0 and not m.aged:
        yield "age", 0, m._replace(aged=True)
    # TargetDown
    if cfg.outage and not m.down:
        yield "target_down", 0, m._replace(down=True)
    if not cfg.audit:
        return
    # AuditRead
    if (
        r.grant != 0
        and m.rd == 0
        and not m.down
        and not any(
            s.road != "none" and alive(s) and s.st != "sent" and s.gid == r.grant
            for s in m.sends
        )
    ):
        yield "audit_read", 0, m._replace(rd=r.grant)
    # AuditExit
    if (
        r.grant != 0
        and r.st != "done"
        and m.slot[r.grant - 1] == "exec"
        and m.rd == r.grant
    ):
        row = drop_mark(
            r._replace(st="refused", holder=NO_OWNER, lapsed_at=0, over=True)
        )
        sends = old(
            tuple(
                s._replace(rcpt="audit")
                if s.road != "none" and s.gid == r.grant and s.rcpt == "none"
                else s
                for s in m.sends
            )
        )
        yield (
            "audit_exit",
            0,
            m._replace(
                row=row,
                sends=sends,
                aged=False,
                fl=0,
                sat=0,
                audited=m.audited + 1,
                rd=0,
            ),
        )


def _pass(m: State) -> State:
    r = m.row
    try_now = m.aged and r.grant != 0 and r.st != "done"
    if try_now and not m.down and m.slot[r.grant - 1] == "free":
        return m._replace(slot=with_slot(m, r.grant - 1, "revoked"))
    reported = r.reported or (
        r.st != "done"
        and r.mark.on
        and lapsed(r)
        and not decided(m)
        and (m.down or (r.grant != 0 and m.slot[r.grant - 1] != "free"))
    )
    since = stamp(r)
    if since == r.since and reported == r.reported:
        return m
    return m._replace(row=r._replace(since=since, reported=reported))


def _verdict_steps(m: State, cfg: Settings) -> Iterator[Step]:
    if not cfg.verdicts:
        return
    r = m.row
    if m.vr == NO_READ:
        yield "verdict_read", 0, m._replace(vr=(latest(r).rev, r.sno))
        return
    rev, sno = m.vr
    exactly = rev == latest(r).rev and sno == r.sno
    for k, kind in enumerate(KINDS):
        if kind == "complete":
            accepted = False
        else:
            if kind == "refuse":
                fits = r.st in ("released", "leased")
            elif kind == "withdraw":
                fits = r.st in ("released", "leased", "refused")
            elif kind == "replace":
                fits = (
                    r.st in ("released", "leased", "refused") and rev < cfg.max_edit + 1
                )
            else:
                fits = r.st in ("done", "withdrawn", "refused")
            accepted = fits and not r.mark.on and exactly
        if not accepted:
            yield f"verdict_{kind}", k, m._replace(vr=NO_READ)
            continue
        txt = m.txt
        if kind == "refuse":
            row = r._replace(st="refused")
        elif kind == "withdraw":
            row = r._replace(st="withdrawn", holder=NO_OWNER, lapsed_at=0)
        elif kind == "replace":
            row = r._replace(
                asg=Dig(other(latest(r).text), rev + 1), pend=NO_PEND, ep=r.ep + 1
            )
        else:
            new_number = r.over and cfg.reopen_number == "new"
            row = drop_mark(
                r._replace(
                    st="released",
                    holder=NO_OWNER,
                    lapsed_at=0,
                    asg=Dig(r.asg.text, rev),
                    att=r.att + 1 if new_number else r.att,
                    over=False if new_number else r.over,
                )
            )
        if kind in ("replace", "reopen"):
            txt = latest(row)
        yield f"verdict_{kind}", k, m._replace(row=row, vr=NO_READ, txt=txt)


def _placer_steps(m: State, cfg: Settings, i: int, p: str) -> Iterator[Step]:
    r = m.row
    me = m.pl[i]
    free_for_me = r.holder == NO_OWNER or lapsed(r)
    # Lease
    if (
        r.st in ("released", "leased")
        and r.gen < cfg.max_gen
        and free_for_me
        and decided(m)
    ):
        row = r._replace(
            holder=p, st="leased", lapsed_at=0, gen=r.gen + 1, since=stamp(r)
        )
        yield (
            "lease",
            i,
            m._replace(
                row=row, pl=with_pl(m, i, Placer("leased", r.gen + 1, DIG0, NO_OWN))
            ),
        )
    # LeaseReview
    if (
        r.st == "refused"
        and r.mark.on
        and r.gen < cfg.max_gen
        and free_for_me
        and any(on_mark(m, s) for s in m.sends)
    ):
        row = r._replace(holder=p, lapsed_at=0, gen=r.gen + 1, since=stamp(r))
        yield (
            "lease_review",
            i,
            m._replace(
                row=row, pl=with_pl(m, i, Placer("leased", r.gen + 1, DIG0, NO_OWN))
            ),
        )
    mine = r.holder == p and me.pc != "idle" and me.gen == r.gen
    # Renew
    if r.st == "leased" and mine and lapsed(r):
        yield "renew", i, m._replace(row=r._replace(lapsed_at=0, since=stamp(r)))
    # Mark
    if (
        r.st == "leased"
        and r.holder == p
        and me.gen == r.gen
        and not r.mark.on
        and r.sno < cfg.max_send
        and any(s.road == "none" for s in m.sends)
        and me.pc in ("leased", "sent")
    ):
        mark = Mark(True, r.att, r.gen, r.asg, r.sno + 1)
        row = r._replace(sno=r.sno + 1, grant=0, since=0, why="none", mark=mark)
        own = Own(mark.att, mark.gen, mark.dig, mark.num)
        yield (
            "mark",
            i,
            m._replace(
                row=row,
                pl=with_pl(m, i, me._replace(pc="marked", asg=DIG0, own=own)),
                aged=False,
                fl=0,
                sat=0,
            ),
        )
    # Send
    if me.pc == "marked":
        free = next((j for j, s in enumerate(m.sends) if s.road == "none"), None)
        if free is not None:
            o = me.own
            send = NO_SEND._replace(
                by=p,
                road="main",
                att=o.att,
                gen=o.gen,
                dig=o.dig,
                ep=r.ep,
                num=o.num,
                st="sent",
                gid=o.num,
                old=not (r.mark.on and r.mark.num == o.num),
            )
            yield (
                "send",
                i,
                m._replace(
                    sends=with_send(m, free, send),
                    pl=with_pl(m, i, me._replace(pc="sent", own=NO_OWN)),
                ),
            )
    # Revoke
    if (
        lapsed(r)
        and r.st != "done"
        and r.grant != 0
        and not m.down
        and m.slot[r.grant - 1] == "free"
    ):
        yield "revoke", i, m._replace(slot=with_slot(m, r.grant - 1, "revoked"))
    # HandBack
    if (
        r.st == "leased"
        and mine
        and not r.mark.on
        and r.gen < cfg.max_gen
        and (lapsed(r) or m.mom < cfg.max_mom)
    ):
        if lapsed(r):
            yield "hand_back", i, m._replace(row=r._replace(st="released"))
        else:
            row = r._replace(lapsed_at=m.mom + 1, st="released")
            yield "hand_back", i, m._replace(row=row, mom=m.mom + 1)
    holds = r.holder == p and r.st == "leased" and me.pc not in ("idle", "marked")
    # Release
    if (
        holds
        and r.mark.on
        and excluded(m)
        and (r.mark.gen < r.gen or r.mark.dig != r.asg or r.pend.rev != 0)
    ):
        yield (
            "release",
            i,
            m._replace(row=drop_mark(r), sends=old(m.sends), aged=False, fl=0, sat=0),
        )
    # ReadAbsent
    if holds and r.mark.on and not any(on_mark(m, s) for s in m.sends):
        moment = review_moment(m)
        row = r._replace(
            st="refused",
            reported=True,
            why="absent" if r.grant != 0 and r.why == "none" else r.why,
            since=moment if r.grant != 0 and r.since == 0 else r.since,
        )
        fl = moment if r.grant != 0 and m.fl == 0 else m.fl
        yield "read_absent", i, m._replace(row=row, fl=fl)
    # Settle
    if (
        r.holder == p
        and me.gen == r.gen
        and me.pc not in ("idle", "marked")
        and r.st in ("leased", "refused")
        and not lapsed(r)
    ):
        for j, s in enumerate(m.sends):
            if s.rcpt in ("ok", "failed", "refused") and on_mark(m, s):
                after = _settle(m, cfg, s)
                if after.row != r:
                    yield "settle", i * len(m.sends) + j, after


def _settle(m: State, cfg: Settings, s: Send) -> State:
    r = m.row
    dropped = {"sends": old(m.sends), "aged": False, "fl": 0, "sat": 0}
    if r.pend.rev != 0:
        row = drop_mark(r._replace(st="released", holder=NO_OWNER, lapsed_at=0))
        return m._replace(row=row, **dropped)
    if s.rcpt == "ok":
        return m._replace(row=r._replace(st="done"))
    if s.rcpt == "failed" and r.att < cfg.max_att:
        row = cleared(r)._replace(att=r.att + 1)
        return m._replace(row=row, **dropped)
    if s.rcpt == "failed":
        moment = review_moment(m)
        row = r._replace(
            st="refused",
            since=moment if r.grant != 0 and r.since == 0 else r.since,
            why="attempts" if r.why == "none" else r.why,
        )
        fl = moment if r.grant != 0 and m.fl == 0 else m.fl
        return m._replace(row=row, fl=fl)
    return m._replace(row=cleared(r), **dropped)


def _send_steps(m: State, cfg: Settings, i: int) -> Iterator[Step]:
    s = m.sends[i]
    if s.road == "none":
        return
    r = m.row

    def to(st: str, **change: object) -> State:
        return m._replace(sends=with_send(m, i, s._replace(st=st, **change)))

    # Duplicate
    if cfg.dups and m.dups < 1:
        free = next((j for j, t in enumerate(m.sends) if t.road == "none"), None)
        if free is not None:
            copy = NO_SEND._replace(
                by=s.by,
                road="main",
                att=s.att,
                gen=s.gen,
                dig=s.dig,
                ep=s.ep,
                num=s.num,
                gid=s.num,
                st="sent",
                old=s.old,
            )
            yield (
                "duplicate",
                i,
                m._replace(sends=with_send(m, free, copy), dups=m.dups + 1),
            )
    if s.st == "sent":
        # Consume / Deny
        if can_grant(m, s):
            yield (
                "consume",
                i,
                m._replace(
                    row=r._replace(grant=s.gid, since=0),
                    sends=with_send(m, i, s._replace(st="granted", yes=True)),
                    aged=False,
                    fl=0,
                    sat=0,
                ),
            )
        else:
            yield "deny", i, to("refused")
    elif s.st == "granted":
        yield "reply", i, to("replied")
    elif s.st == "replied":
        yield "claim", i, to("claimed", claim="written")
    elif s.st == "claimed":
        # TakeSlot
        if m.slot[s.gid - 1] == "free":
            yield (
                "take_slot",
                i,
                m._replace(
                    slot=with_slot(m, s.gid - 1, "exec"),
                    sends=with_send(m, i, s._replace(st="slotted")),
                ),
            )
            # RefuseStart
            yield (
                "refuse_start",
                i,
                m._replace(
                    slot=with_slot(m, s.gid - 1, "revoked"),
                    sends=with_send(m, i, s._replace(st="refused", rcpt="refused")),
                ),
            )
        else:
            yield "take_slot", i, to("refused")
    elif s.st == "slotted":
        yield "exec", i, to("running", ran=True)
    elif s.st == "running":
        if not s.evid:
            sat = m.mom + 1 if s.gid == r.grant else m.sat
            yield (
                "seen",
                i,
                m._replace(sends=with_send(m, i, s._replace(evid=True)), sat=sat),
            )
        else:
            yield "end", i, to("ended")
    elif s.st == "ended":
        yield "receipt_ok", i, to("done", rcpt="ok")
        yield "receipt_failed", i, to("done", rcpt="failed")
    # Die
    if cfg.deaths and alive(s):
        yield "die", i, to("dead")
