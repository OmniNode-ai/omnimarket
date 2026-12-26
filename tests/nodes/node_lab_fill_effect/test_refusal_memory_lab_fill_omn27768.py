# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refusal memory: a lasting brief refusal is kept with its reason kind and the state it waits on (OMN-27768).

The fill used to park a ticket for ``park_hours`` after ``park_after`` brief-check refusals whatever the reason, so a
refusal that depends on a state (a live holder, a ticket state, a merged pull request) was retried on a clock and not
when that state changed, and a merged implementation was rebuilt as a fill brief on every tick.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.lab_fill.model_lab_fill_closer import ModelLabFillTerminalRow
from omnimarket.models.ticket_query.model_ticket_facts import ModelTicketFactsOutput
from omnimarket.nodes.node_lab_fill_effect.handlers import (
    HandlerLabFillLaunch,
    HandlerLabFillTick,
)
from omnimarket.nodes.node_lab_fill_effect.models import ModelLabFillTickResult
from omnimarket.nodes.node_lab_fill_effect.protocols import (
    LabFillClaimFacts,
    LabFillCommandOutcome,
    LabFillPortError,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_adapters import (
    LocalMergedWork,
    LocalOwnerReader,
)

from .fakes import (
    FakeApproved,
    FakeBlocks,
    FakeChecks,
    FakeClock,
    FakeMerged,
    FakeOwners,
    FakeRunner,
)
from .test_golden_chain_lab_fill_zero_placement import (
    DETACHED,
    Memory,
    _request,
    _row,
)

pytestmark = pytest.mark.unit

HELD = LabFillCommandOutcome(
    2, "REMOTE-LANE-LIVE-CLAIM-REFUSED ticket held by live lane lane-holder-1\n", ""
)
STALE = LabFillCommandOutcome(
    2, "REMOTE-LANE-TICKET-STATE-REFUSED ticket-state-ack is stale\n", ""
)


@dataclass
class TypedRunner(FakeRunner):
    """Answers each ticket with its scripted outcome; detaches the rest."""

    outcomes: Mapping[str, LabFillCommandOutcome] = field(default_factory=dict)

    def run(
        self, args: Any, *, env: Mapping[str, str], timeout_s: float
    ) -> LabFillCommandOutcome:
        self.calls.append((list(args), dict(env), timeout_s))
        return self.outcomes.get(args[args.index("--ticket") + 1], DETACHED)

    def tickets(self) -> list[str]:
        return [c[0][c[0].index("--ticket") + 1] for c in self.calls]


@dataclass
class States:
    """The Linear state type per ticket; ``fail`` makes every read refuse."""

    types: dict[str, str] = field(default_factory=dict)
    fail: bool = False

    def read(self, ticket: str) -> ModelTicketFactsOutput:
        if self.fail:
            raise LabFillPortError("linear unreadable")
        return ModelTicketFactsOutput(
            identifier=ticket, state_type=self.types.get(ticket, "backlog")
        )


@dataclass
class TypedOwners(FakeOwners):
    """No owner of any ticket; the TERMINAL lanes and ticket states are the world's."""

    terminal_source: FakeMerged | None = None
    states: States | None = None

    def ended_lanes(self, ticket: str) -> list[str]:
        assert self.terminal_source is not None
        return [t.lane for t in self.terminal_source.terminal_rows(ticket)]

    def ticket_state(self, ticket: str) -> str:
        assert self.states is not None
        return self.states.read(ticket).state_type


@dataclass
class World:
    handler: HandlerLabFillTick
    runner: TypedRunner
    memory: Memory
    clock: FakeClock
    merged: FakeMerged
    states: States
    checks: FakeChecks
    tmp: Path

    def tick(self, **kw: Any) -> ModelLabFillTickResult:
        self.clock.t += 1200
        kw.setdefault(
            "alarm_after", 999
        )  # the idle alarm's diagnose lane is not under test
        return self.handler.handle(_request(self.tmp, **kw))

    def refused_tickets(self) -> list[str]:
        return self.runner.tickets()


def _world(
    tmp_path: Path,
    rows: list[dict[str, object]],
    outcomes: Mapping[str, LabFillCommandOutcome],
    merged: FakeMerged | None = None,
) -> World:
    runner = TypedRunner(outcomes=outcomes)
    clock, memory, states = FakeClock(), Memory(), States()
    merged = merged if merged is not None else FakeMerged()
    checks = FakeChecks()
    approved = FakeApproved(rows={str(r["id"]): r for r in rows}, all_rows=rows)
    launch = HandlerLabFillLaunch(
        merged=merged,
        checks=checks,
        approved=approved,
        blocks=FakeBlocks(),
        runner=runner,
        clock=clock,
    )
    handler = HandlerLabFillTick(
        approved=approved,
        owners=TypedOwners(
            claims_facts=LabFillClaimFacts(
                index={}, open_claims=[], staleness_hours=12
            ),
            terminal_source=merged,
            states=states,
        ),
        launch=launch,
        clock=clock,
        memory_reader=memory,
        memory_writer=memory,
    )
    return World(handler, runner, memory, clock, merged, states, checks, tmp_path)


def _terminal(ticket: str, lane: str) -> ModelLabFillTerminalRow:
    return ModelLabFillTerminalRow(
        ticket=ticket, lane=lane, at="2026-10-17T10:30:00Z", outcome="done"
    )


def _kept(world: World) -> dict[str, Any]:
    file = world.memory.files["/state/lab-fill-tick-memory.json"]
    kept = file["refusals"]
    assert isinstance(kept, dict)
    return kept


# AC1


def test_refusal_memory_record_keeps_each_typed_refusal_with_kind_and_state(
    tmp_path: Path,
) -> None:
    merged = FakeMerged(by_ticket={"OMN-3": ("omnimarket#9",)})
    world = _world(
        tmp_path,
        [_row(1), _row(2), _row(3)],
        {"OMN-1": HELD, "OMN-2": STALE},
        merged,
    )
    world.states.types["OMN-2"] = "backlog"
    world.tick()
    kept = _kept(world)
    assert kept["OMN-1"]["kind"] == "held-by-live-lane"
    assert kept["OMN-1"]["holders"] == ["lane-holder-1"]
    assert "lane-holder-1" in kept["OMN-1"]["awaits"]
    assert kept["OMN-2"]["kind"] == "stale-ack"
    assert kept["OMN-2"]["state"] == "backlog"
    assert kept["OMN-3"]["kind"] == "merged-implementation"
    assert kept["OMN-3"]["prs"] == ["omnimarket#9"]


def test_refusal_memory_record_does_not_keep_an_unread_or_untyped_refusal(
    tmp_path: Path,
) -> None:
    untyped = LabFillCommandOutcome(
        2, "REMOTE-LANE-MINT-REFUSED a lab lane cannot mint a ticket\n", ""
    )
    world = _world(tmp_path, [_row(1), _row(2)], {"OMN-1": untyped, "OMN-2": STALE})
    world.states.fail = (
        True  # the ticket state cannot be read: the refusal waits on nothing known
    )
    world.tick()
    assert _kept(world) == {}


# AC2


def test_refusal_memory_held_ticket_is_skipped_by_every_later_tick(
    tmp_path: Path,
) -> None:
    world = _world(tmp_path, [_row(1)], {"OMN-1": HELD})
    first = world.tick()
    print(_tick_line(1, first, world))
    assert world.refused_tickets() == ["OMN-1"]
    checks_before = len(world.checks.calls)
    for _ in range(5):  # well past park_hours of 24 at 20 minutes a tick
        world.clock.t += 6 * 3600
        again = world.tick()
        print(_tick_line(2, again, world))
        assert again.dispatched == ()
        assert [(s.ticket, s.reason) for s in again.skipped] == [
            ("OMN-1", "refusal-memory:held-by-live-lane")
        ]
    assert world.refused_tickets() == ["OMN-1"], "no brief and no runner call later"
    assert len(world.checks.calls) == checks_before, "no check started"
    briefs = sorted(Path(_request(tmp_path).brief_dir).glob("*.md"))
    assert len(briefs) == 1, "the one brief of the first tick, none built since"


def _tick_line(n: int, result: ModelLabFillTickResult, world: World) -> str:
    """One readable line per tick, for the lab readback of the held ticket (AC6)."""
    return (
        f"TICK {n}: dispatched={[d.ticket for d in result.dispatched]} "
        f"skipped={[(s.ticket, s.reason, s.detail) for s in result.skipped]} "
        f"waiting={[(w.ticket, w.kind, w.awaits) for w in result.waiting]} "
        f"runner_calls_for_held_ticket={world.refused_tickets().count('OMN-1')}"
    )


@dataclass
class LedgerRows:
    """A ledger rows reader answering the CLAIM and TERMINAL rows of the asked kinds."""

    lines: tuple[str, ...]

    def rows(
        self,
        *,
        reader: str,
        window_hours: int,
        kinds: tuple[str, ...] = (),
        lanes: tuple[str, ...] = (),
        ticket: str = "",
    ) -> tuple[str, ...]:
        return tuple(
            x for x in self.lines if x.split(" | ")[1] in kinds and ticket in x
        )


def _ledger(kind: str, at: str, lane: str = "lane-holder-1") -> str:
    return f"2026-10-17T{at}Z | {kind} | lane={lane} | ticket=OMN-1"


@pytest.mark.parametrize(
    ("lines", "ended"),
    [
        ((_ledger("TERMINAL", "09:00:00"), _ledger("CLAIM", "10:00:00")), []),
        ((_ledger("CLAIM", "10:00:00"), _ledger("TERMINAL", "09:00:00")), []),
        (
            (
                _ledger("TERMINAL", "09:00:00"),
                _ledger("CLAIM", "10:00:00"),
                _ledger("TERMINAL", "11:00:00"),
            ),
            ["lane-holder-1"],
        ),
    ],
)
def test_refusal_memory_held_by_a_holder_that_claimed_again_after_its_terminal(
    lines: tuple[str, ...], ended: list[str]
) -> None:
    work = LocalMergedWork(reader=LocalOwnerReader(), rows=LedgerRows(lines))
    assert list(work.ended_lanes("OMN-1")) == ended


# AC3


def test_refusal_memory_merged_is_routed_to_proof_close_and_not_rebuilt(
    tmp_path: Path,
) -> None:
    merged = FakeMerged(by_ticket={"OMN-3": ("omnimarket#9",)})
    world = _world(tmp_path, [_row(3)], {}, merged)
    first = world.tick()
    assert world.runner.calls == [], "the gate routes it before any runner call"
    assert first.dispatched == ()
    briefs = {p.name for p in Path(_request(tmp_path).brief_dir).glob("*.md")}
    second = world.tick()
    assert {p.name for p in Path(_request(tmp_path).brief_dir).glob("*.md")} == briefs
    assert [(s.ticket, s.reason) for s in second.skipped] == [
        ("OMN-3", "refusal-memory:merged-implementation")
    ]
    assert [(w.ticket, w.kind) for w in second.waiting] == [
        ("OMN-3", "merged-implementation")
    ]
    assert second.waiting[0].routed_to
    assert "omnimarket#9" in second.waiting[0].awaits
    # the same ticket merged on the first tick is listed for proof-close on that tick too
    assert [w.ticket for w in first.waiting] == ["OMN-3"]


# AC4


def test_refusal_memory_readmit_on_a_changed_ticket_state(tmp_path: Path) -> None:
    world = _world(tmp_path, [_row(2)], {"OMN-2": STALE})
    world.states.types["OMN-2"] = "backlog"
    world.tick()
    held = world.tick()
    assert [s.reason for s in held.skipped] == ["refusal-memory:stale-ack"]
    assert world.refused_tickets() == ["OMN-2"]
    world.states.types["OMN-2"] = "started"
    world.runner.outcomes = {}
    after = world.tick()
    assert [d.ticket for d in after.dispatched] == ["OMN-2"]
    assert "OMN-2" not in _kept(world)


def test_refusal_memory_readmit_on_the_holder_terminal(tmp_path: Path) -> None:
    world = _world(tmp_path, [_row(1)], {"OMN-1": HELD})
    world.tick()
    assert [s.reason for s in world.tick().skipped] == [
        "refusal-memory:held-by-live-lane"
    ]
    world.merged.terminals = (_terminal("OMN-1", "some-other-lane"),)
    assert [s.reason for s in world.tick().skipped] == [
        "refusal-memory:held-by-live-lane"
    ], "another lane's TERMINAL does not free the ticket"
    world.merged.terminals = (_terminal("OMN-1", "lane-holder-1"),)
    world.runner.outcomes = {}
    after = world.tick()
    assert [d.ticket for d in after.dispatched] == ["OMN-1"]


# AC5


def test_refusal_memory_listing_once_per_tick_and_slots_go_to_unskipped(
    tmp_path: Path,
) -> None:
    world = _world(
        tmp_path, [_row(1), _row(2), _row(4), _row(5)], {"OMN-1": HELD, "OMN-2": STALE}
    )
    world.tick(hosts=_one_host())
    world.runner.calls.clear()
    second = world.tick(hosts=_one_host())
    assert [(w.ticket, w.kind) for w in second.waiting] == [
        ("OMN-1", "held-by-live-lane"),
        ("OMN-2", "stale-ack"),
    ]
    assert all(w.awaits for w in second.waiting)
    assert sorted(s.ticket for s in second.skipped) == ["OMN-1", "OMN-2"]
    assert world.runner.tickets() == ["OMN-4"], "the one slot went to an unskipped item"
    assert [d.ticket for d in second.dispatched] == ["OMN-4"]


def _one_host() -> Any:
    from omnimarket.nodes.node_lab_fill_effect.models import ModelLabFillTickHost

    return (ModelLabFillTickHost(host="host-a", free=1),)
