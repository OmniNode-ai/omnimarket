# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The judge and the stand-in world are right by themselves.

The judge is run over the model's own paths before it judges anything else, the
world is held to the model step by step, and each control of the world is shown
apart: what the count says when one protection of the stand-in is switched off.
"""

from __future__ import annotations

import pytest

from tests.nodes.node_placer_row_reducer import queue_judge as judge
from tests.nodes.node_placer_row_reducer import queue_model as qm
from tests.nodes.node_placer_row_reducer import queue_world as qw
from tests.nodes.node_placer_row_reducer.queue_conformance import walk

History = tuple[qw.Action, ...]


def run(
    bounds: qw.Bounds, history: History
) -> tuple[qw.World, list[str], list[str | None]]:
    """Run a history written by hand; every step must be one the world can take."""
    queue = qw.Queue(bounds)
    world = queue.initial()
    faults: list[str] = []
    answers: list[str | None] = []
    for name, arg in history:
        hold = name.startswith("hold:")
        action = (name.removeprefix("hold:"), arg)
        if action[0] != "commit":
            assert action in set(queue.actions(world)), (action, answers)
        step = queue.apply(world, action, hold=hold)
        assert step is not None, (action, answers)
        world = step.world
        faults += step.faults
        answers.append(step.decision.reason.value if step.decision else None)
    return world, faults, answers


def executions(world: qw.World) -> int:
    return sum(s.ran for s in world.sends)


# lease, mark and send by the first placer
SENT: History = (("lease", 0), ("mark", 0), ("send", 0))


def started(j: int) -> History:
    """From an approved launch to its execution."""
    return (("reply", j), ("claim", j), ("take_slot", j), ("exec", j))


def finished(j: int, how: str) -> History:
    return (("seen", j), ("report_seen", j), ("end", j), (f"receipt_{how}", j))


def test_queue_event_world_model_program_counts_what_the_checker_counted() -> None:
    cfg, generated, distinct = qm.RECORDED["Model_reopened"]
    start = qm.initial(cfg)
    seen, todo, steps = {start}, [start], 1
    while todo:
        model = todo.pop()
        for action, _, nxt in qm.successors(model, cfg):
            steps += qm.checker_count(model, cfg, action)
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    assert (steps, len(seen)) == (generated, distinct)


@pytest.mark.parametrize(
    "cfg",
    [
        qm.RECORDED["Model_reopened"][0],
        qm.Settings(deaths=True, audit=True, verdicts=True, lapses=False),
    ],
    ids=["reopened", "audit_reopen"],
)
def test_queue_event_world_judge_calls_no_model_path_a_fault(cfg: qm.Settings) -> None:
    # the long run judges every state of every recorded case
    states, steps, faults = judge.judge_model(cfg, max_states=60000)
    assert states > 50000
    assert steps > states
    assert faults == {}


def test_queue_event_world_judge_sees_the_models_own_planted_reopen() -> None:
    cfg = qm.Settings(
        deaths=True, audit=True, verdicts=True, lapses=False, reopen_number="same"
    )
    _, _, faults = judge.judge_model(cfg, stop_at_first=True)
    assert judge.STARTED_TWICE_ATTEMPT in faults


@pytest.mark.parametrize(
    "bounds",
    [
        qw.Bounds(edits=True, lapses=False),
        qw.Bounds(
            audit=True,
            verdicts=True,
            deaths=True,
            lapses=False,
            max_mom=0,
            no_reopen_after_exit=True,
        ),
        qw.Bounds(dups=True, lost=True, aging=True, lapses=False),
    ],
    ids=["edits", "audit_verdicts", "messages"],
)
def test_queue_event_world_every_history_is_a_path_of_the_model(
    bounds: qw.Bounds,
) -> None:
    pairs, matched, _, departure = walk(qw.Queue(bounds), budget_states=4000)
    assert departure is None
    assert pairs > 1000
    assert matched > 1000


# ---- the world's own controls, each apart ------------------------------------
RACE: History = (("hold:lease", 0), ("lease", 1), ("commit", 0))


def test_queue_event_world_two_placers_read_one_version_and_one_is_stored() -> None:
    world, faults, answers = run(qw.Bounds(), RACE)
    assert answers[1:] == ["applied", "applied"]  # both are proposals
    assert (world.row.holder, world.row.lease_number) == ("p2", 1)
    assert [p.pc for p in world.pl] == ["idle", "leased"]
    assert faults == []


DOUBLE_APPROVAL: History = (
    *SENT,
    ("duplicate", 0),
    ("hold:consume", 0),
    ("consume", 1),
    ("commit", 0),
    ("reply", 0),
    ("claim", 0),
    ("take_slot", 0),
    ("reply", 1),
    ("claim", 1),
    ("take_slot", 1),
)


@pytest.mark.parametrize(
    ("version_check", "approvals"), [(True, 1), (False, 2)], ids=["right", "no_check"]
)
def test_queue_event_world_store_without_version_check_is_counted(
    version_check: bool, approvals: int
) -> None:
    bounds = qw.Bounds(dups=True, version_check=version_check)
    queue = qw.Queue(bounds)
    world = queue.initial()
    faults: list[str] = []
    for name, arg in DOUBLE_APPROVAL:
        hold = name.startswith("hold:")
        step = queue.apply(world, (name.removeprefix("hold:"), arg), hold=hold)
        if step is None:
            continue  # a refused launch has nothing to reply to
        world, faults = step.world, faults + list(step.faults)
    slotted = [j for j, s in enumerate(world.sends) if s.st == "slotted"]
    assert len(slotted) == 1
    world = queue.apply(world, ("exec", slotted[0])).world
    assert sum(s.yes for s in world.sends) == approvals
    assert executions(world) == 1
    assert (judge.APPROVED_TWICE in faults) is (not version_check)


@pytest.mark.parametrize(
    ("exclusion", "ran"), [(True, 1), (False, 2)], ids=["right", "no_exclusion"]
)
def test_queue_event_world_two_deliveries_of_one_approval_at_the_slot(
    exclusion: bool, ran: int
) -> None:
    """One approval, two attempts to take the slot."""
    queue = qw.Queue(qw.Bounds(redeliver=True, slot_exclusion=exclusion))
    world = queue.initial()
    faults: list[str] = []
    history = (*SENT, ("consume", 0), ("redeliver", 0))
    history += (("reply", 0), ("claim", 0), ("reply", 1), ("claim", 1))
    history += (("take_slot", 0), ("take_slot", 1), ("exec", 0), ("exec", 1))
    for action in history:
        step = queue.apply(world, action)
        assert step is not None
        world, faults = step.world, faults + list(step.faults)
    assert sum(s.yes for s in world.sends if not s.copy) == 1
    assert executions(world) == ran
    assert (judge.STARTED_TWICE_GRANT in judge.check_state(queue.view(world))) is (
        not exclusion
    )


def test_queue_event_world_second_grant_at_one_attempt_is_counted() -> None:
    first = judge.Run(1, 1, 1, True, True, "audit", "dead", "exec", False)
    second = first._replace(gid=2, rcpt="none", st="running")
    line = judge.View("leased", 1, 1, 1, 2, True, (first, second))
    assert judge.check_state(line) == (judge.STARTED_TWICE_ATTEMPT,)


# ---- histories written by hand, the answer known -----------------------------
def test_queue_event_world_a_clean_history_ends_done_with_one_start() -> None:
    history = (*SENT, ("consume", 0), *started(0), *finished(0, "ok"), ("settle", 0))
    world, faults, _ = run(qw.Bounds(), history)
    assert (world.row.phase.value, executions(world), faults) == ("done", 1, [])


def test_queue_event_world_a_failed_last_attempt_waits_for_a_person() -> None:
    history = (*SENT, ("consume", 0), *started(0), *finished(0, "failed"))
    world, faults, answers = run(qw.Bounds(), (*history, ("settle", 0), ("settle", 0)))
    assert (world.row.phase.value, world.row.attempt) == ("in_review", 1)
    assert answers[-1] == "no_change"  # no automatic retry, and the replay is inert
    assert (executions(world), faults) == (1, [])


def test_queue_event_world_an_approval_is_not_written_after_the_lease_lapsed() -> None:
    history = (*SENT, ("hold:consume", 0), ("lapse", 0), ("commit", 0))
    world, _, _ = run(qw.Bounds(), history)
    assert not world.row.consumed
    assert world.sends[0].st == "refused"
    assert sum(s.yes for s in world.sends) == 0


def test_queue_event_world_a_renewed_lease_takes_a_fresh_approval() -> None:
    history = (*SENT, ("lapse", 0), ("renew", 0), ("consume", 0))
    world, faults, _ = run(qw.Bounds(), history)
    assert world.row.consumed
    assert world.sends[0].yes
    assert faults == []


def test_queue_event_world_a_late_send_keeps_the_first_placers_identity() -> None:
    history = (*SENT, ("lapse", 0), ("lease", 1), ("release", 1), ("mark", 1))
    history += (("send", 1), ("consume", 0), ("consume", 1))
    world, faults, answers = run(qw.Bounds(), history)
    assert [s.by for s in world.sends] == ["p1", "p2"]
    assert answers[-2:] == ["stale", "applied"]
    assert faults == []


def test_queue_event_world_wrapper_acceptance_then_death_starts_nothing() -> None:
    history = (*SENT, ("consume", 0), ("reply", 0), ("claim", 0), ("take_slot", 0))
    bounds = qw.Bounds(deaths=True)
    world, faults, answers = run(bounds, (*history, ("wrapper", 0), ("die", 0)))
    assert answers[-2] == "no_evidence"
    assert (executions(world), faults) == (0, [])


def test_queue_event_world_a_settlement_lapsing_before_its_write_loses() -> None:
    history = (*SENT, ("consume", 0), *started(0), *finished(0, "ok"))
    history += (("hold:settle", 0), ("lapse", 0), ("commit", 0))
    world, _, _ = run(qw.Bounds(), history)
    assert world.row.phase.value == "leased"


def test_queue_event_world_a_receipt_stays_valid_across_a_takeover() -> None:
    history = (*SENT, ("consume", 0), *started(0), *finished(0, "ok"))
    history += (("lapse", 0), ("lease", 1), ("settle", 1))
    world, faults, _ = run(qw.Bounds(), history)
    assert world.row.assignment is not None
    assert (world.row.assignment.lease_number, world.row.lease_number) == (1, 2)
    assert (world.row.phase.value, faults) == ("done", [])


@pytest.mark.parametrize("revoke_first", [True, False])
def test_queue_event_world_a_lapsed_but_approved_launch_and_the_revocation(
    revoke_first: bool,
) -> None:
    head = (*SENT, ("consume", 0), ("lapse", 0))
    head += (("revoke", 1),) if revoke_first else ()
    history = (*head, ("reply", 0), ("claim", 0), ("take_slot", 0))
    history += () if revoke_first else (("exec", 0),)
    world, faults, _ = run(qw.Bounds(), history)
    assert executions(world) == (0 if revoke_first else 1)
    assert faults == []


def test_queue_event_world_the_same_text_at_a_new_revision_is_not_approved() -> None:
    bounds = qw.Bounds(edits=True, max_edit=2)
    history = (*SENT, ("reassign", 1), ("reassign", 0), ("consume", 0))
    world, faults, answers = run(bounds, history)
    assert (world.row.accepted.digest, world.row.accepted.number) == ("a", 3)
    assert answers[-1] == "stale"
    assert faults == []


def test_queue_event_world_a_refused_start_frees_the_same_attempt() -> None:
    history = (*SENT, ("consume", 0), ("reply", 0), ("claim", 0), ("refuse_start", 0))
    history += (("settle", 0), ("mark", 0), ("send", 0), ("consume", 1), *started(1))
    world, faults, _ = run(qw.Bounds(), history)
    assert (world.row.attempt, executions(world), faults) == (1, 1, [])


def test_queue_event_world_a_stale_audit_reading_leaves_the_newer_grant() -> None:
    bounds = qw.Bounds(audit=True, max_att=2)
    history = (*SENT, ("consume", 0), *started(0), *finished(0, "failed"))
    history += (("audit_read", 0), ("settle", 0), ("mark", 0), ("send", 0))
    history += (("consume", 1), ("reply", 1), ("claim", 1), ("take_slot", 1))
    world, faults, answers = run(bounds, (*history, ("audit_exit", 0)))
    assert answers[-1] == "stale"
    assert faults == []
    assert world.row.assignment is not None
    assert world.row.consumed


def test_queue_event_world_a_waiting_revision_promoted_by_the_exit() -> None:
    bounds = qw.Bounds(audit=True, verdicts=True, deaths=True, edits=True)
    history = (*SENT, ("consume", 0), ("reassign", 1), ("reply", 0), ("claim", 0))
    history += (("take_slot", 0), ("die", 0), ("audit_read", 0), ("audit_exit", 0))
    history += (("verdict_read", 0), ("verdict", 4))
    world, faults, _ = run(bounds, history)
    assert (world.row.phase.value, world.row.attempt) == ("open", 1)
    assert (world.row.accepted.number, faults) == (2, [])


def test_queue_event_world_an_old_failed_receipt_opens_the_newer_text() -> None:
    bounds = qw.Bounds(edits=True)
    history = (*SENT, ("consume", 0), *started(0), *finished(0, "failed"))
    history += (("settle", 0), ("reassign", 1), ("settle", 0))
    world, faults, _ = run(bounds, history)
    assert (world.row.phase.value, world.row.accepted.number) == ("open", 2)
    assert (world.row.attempt, faults) == (1, [])


@pytest.mark.parametrize(("slot", "faulted"), [("exec", False), ("free", True)])
def test_queue_event_world_a_second_delivery_behind_a_taken_slot_cannot_start(
    slot: str, faulted: bool
) -> None:
    ran = judge.Run(1, 1, 1, True, True, "failed", "done", "exec", False)
    again = ran._replace(ran=False, rcpt="none", st="granted", slot=slot, copy=True)
    before = judge.View("leased", 1, 1, 2, 1, True, (ran, again))
    after = before._replace(att=2, mark=0, consumed=False)
    found = judge.check_step(before, "settle", 1, after)
    assert (judge.NEXT_WHILE_LIVE in found) is faulted
