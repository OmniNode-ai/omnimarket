# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whole histories for the bus step, from first lease to the end of the line.

A history is the steps of the world. A step that sends an event carries the
command for the node's command topic, read from its contract, as this world
sends it when the reducer answers correctly. The sender of the next step reads
the line from the reducer's answer, never from this file. Nothing here is sent.

``python -m tests.nodes.node_placer_row_reducer.queue_bus`` writes the files.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_placer_row_reducer.handlers.handler_placer_row_reducer import (
    HandlerPlacerRowReducer,
)
from tests.nodes.node_placer_row_reducer import queue_judge as judge
from tests.nodes.node_placer_row_reducer import queue_planted as planted
from tests.nodes.node_placer_row_reducer import queue_world as qw
from tests.nodes.node_placer_row_reducer.queue_search import search

FOLDER = Path(__file__).with_name("histories")
CONTRACT = Path(inspect.getfile(HandlerPlacerRowReducer)).parents[1] / "contract.yaml"

# every planted fault that stands for a way of starting a job twice, the reopen
# after an audited exit first. Each with the judged fault its history must show.
WAYS: tuple[tuple[str, str], ...] = (
    ("reopen_keeps_attempt_number", judge.STARTED_TWICE_ATTEMPT),
    ("lost_answer_treated_as_not_started", judge.STARTED_TWICE_ATTEMPT),
    ("consume_twice", judge.APPROVED_ON_CONSUMED),
    ("applied_answer_with_line_unchanged", qw.BAD_APPROVAL_UNCHANGED),
    ("receipt_of_older_grant_settles", judge.LATE_CHANGED),
    ("doubled_answer_counted_twice", judge.LATE_CHANGED),
    ("refusal_leaves_the_grant_usable", judge.APPROVED_TWICE),
    ("stale_audit_reading_accepted", judge.UNRESOLVED_DROPPED),
    ("same_text_compared_by_digest_alone", judge.OLD_TEXT_STARTED),
    ("foreign_assignment_digest_accepted", qw.BAD_IDENTITY),
    ("foreign_lease_generation_accepted", qw.BAD_IDENTITY),
    ("consume_after_lease_end", qw.BAD_APPROVAL_LEASE),
)
# where the second start itself needs more than the planted fault's own bounds
WIDER: dict[str, qw.Bounds] = {
    "lost_answer_treated_as_not_started": qw.Bounds(
        verdicts=True,
        max_att=2,
        max_mom=2,
        lapses=False,
        no_reopen_after_exit=True,
    ),
}


def command_topic() -> str:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return str(contract["runtime_dispatch"]["command_topic"])


def fault_of(name: str) -> planted.Planted:
    return next(f for f in planted.FAULTS if f.name == name)


def find(name: str, shows: str) -> tuple[qw.Bounds, tuple[qw.Action, ...]]:
    """The shortest history with which the planted fault shows what it stands for."""
    fault = fault_of(name)
    bounds = WIDER.get(name, fault.bounds)
    report = search(qw.Queue(bounds, planted.load(fault)), stop_at=shows)
    if shows not in report.found:
        raise LookupError(f"{name}: no history shows: {shows}")
    return bounds, report.found[shows].history


def finish(
    queue: qw.Queue, history: tuple[qw.Action, ...]
) -> tuple[qw.World, list[qw.Action]]:
    """Run the history, then drive the line on to its end."""
    world = queue.initial()
    taken: list[qw.Action] = []
    for action in history:
        step = queue.apply(world, action)
        if step is not None:
            world = step.world
            taken.append(action)
    for _ in range(3):
        if queue.eligible(world):
            _, steps = queue.completion(world)
        elif (j := queue.stored_receipt(world)) is not None:
            _, steps = queue.settlement(world, j)
        else:
            break
        if not steps:
            break
        for action in steps:
            step = _free(queue).apply(world, action)
            if step is None:
                break
            world = step.world
            taken.append(action)
    return world, taken


def _free(queue: qw.Queue) -> qw.Queue:
    """The same world with the model's small bounds lifted, as a continuation is."""
    bounds = qw.replace(queue.bounds, max_gen=99, max_send=99, max_launch=99)
    return qw.Queue(bounds, queue.reducer)


def run(
    bounds: qw.Bounds, history: tuple[qw.Action, ...], reducer: Any
) -> tuple[list[dict[str, object]], qw.World, list[str]]:
    """The steps as recorded, the last world and every fault shown on the way."""
    queue = _free(qw.Queue(bounds, reducer))
    world = queue.initial()
    topic = command_topic()
    steps: list[dict[str, object]] = []
    faults: list[str] = []
    for name, arg in history:
        step = queue.apply(world, (name, arg))
        if step is None:
            continue
        world = step.world
        faults += step.faults
        record: dict[str, object] = {"step": name, "which": arg}
        if step.request is not None and step.decision is not None:
            record["topic"] = topic
            record["command"] = step.request.model_dump(mode="json")
            record["answer"] = step.decision.reason.value
        steps.append(record)
    return steps, world, list(dict.fromkeys(faults))


def counts(world: qw.World) -> dict[str, int]:
    """How often each thing was approved and started, whatever the reducer said."""
    ran = [s for s in world.sends if s.ran]
    per_attempt = [sum((s.rev, s.att) == (r.rev, r.att) for s in ran) for r in ran]
    approved = [s.num for s in world.sends if s.yes and not s.copy]
    return {
        "executions": len(ran),
        "most_executions_of_one_revision_and_attempt": max(per_attempt, default=0),
        "most_approvals_of_one_grant": max(map(approved.count, approved), default=0),
    }


def document(name: str, shows: str) -> dict[str, object]:
    bounds, history = find(name, shows)
    _, whole = finish(qw.Queue(bounds), history)
    steps, world, faults = run(bounds, tuple(whole), HandlerPlacerRowReducer())
    return {
        "synthetic": True,
        "way": name,
        "faulty_reducer_shows": shows,
        "history_found": [list(a) for a in history],
        "history_whole": [list(a) for a in whole],
        "bounds": {
            k: v for k, v in vars(bounds).items() if v != getattr(qw.Bounds(), k)
        },
        "right_count": {
            "most_executions_of_one_revision_and_attempt": 1,
            "most_approvals_of_one_grant": 1,
        },
        "count_with_the_reducer_that_wrote_this_file": counts(world),
        "faults_with_the_reducer_that_wrote_this_file": faults,
        "line_at_the_end": world.row.phase.value,
        "steps": steps,
    }


def write_all(folder: Path = FOLDER) -> list[Path]:
    folder.mkdir(exist_ok=True)
    written = []
    for i, (name, shows) in enumerate(WAYS, start=1):
        path = folder / f"{i:02d}_{name}.json"
        text = json.dumps(document(name, shows), indent=1, sort_keys=True)
        path.write_text(text + "\n", encoding="utf-8")
        written.append(path)
    return written


if __name__ == "__main__":
    for path in write_all():
        data = json.loads(path.read_text(encoding="utf-8"))
        print(
            path.name,
            len(data["steps"]),
            data["count_with_the_reducer_that_wrote_this_file"],
            data["line_at_the_end"],
            data["faults_with_the_reducer_that_wrote_this_file"],
        )
