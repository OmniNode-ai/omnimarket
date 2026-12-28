# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Histories made by a program from the queue model, run through the handler.

No step of any history here is written down: the program takes every action of
the model's table that the world offers, shortest history first, and the judge
counts. The reducer with the known fault (a reopen keeps the attempt number) is
made from the handler's own answer, so the test means the same whether or not
the handler under it has been repaired.

These tests do NOT assert that the handler is free of that fault. The long run
(``queue_long_run``) searches the handler with nothing left out and fails on any
fault it shows.
"""

from __future__ import annotations

import inspect
import json
from collections import Counter

import pytest

from omnimarket.nodes.node_placer_row_reducer.models.model_placer_row import (
    ModelPlacerRowRequest,
)
from tests.nodes.node_placer_row_reducer import queue_bus as bus
from tests.nodes.node_placer_row_reducer import queue_judge as judge
from tests.nodes.node_placer_row_reducer import queue_planted as planted
from tests.nodes.node_placer_row_reducer import queue_world as qw
from tests.nodes.node_placer_row_reducer.queue_search import (
    search,
    shorten,
    walks,
)

# every action kind of the audit, reopen and death scope; no lapse, to stay short
SHORT = qw.Bounds(audit=True, verdicts=True, deaths=True, lapses=False)
KNOWN = planted.FAULTS[0]
HISTORY_FILES = sorted(bus.FOLDER.glob("*.json"))


def test_queue_event_histories_find_the_double_start_without_being_told() -> None:
    queue = qw.Queue(SHORT, planted.load(KNOWN))
    report = search(queue, stop_at=judge.STARTED_TWICE_ATTEMPT)
    history = report.found[judge.STARTED_TWICE_ATTEMPT].history

    assert shorten(queue, history, judge.STARTED_TWICE_ATTEMPT) == history
    names = [name for name, _ in history]
    assert names.index("audit_exit") < names.index("verdict")
    assert Counter(names)["consume"] == 2
    assert Counter(names)["exec"] == 2
    print("\n".join(f"{n}. {name} {arg}" for n, (name, arg) in enumerate(history, 1)))


@pytest.mark.parametrize(
    "bounds",
    [
        qw.Bounds(edits=True, lapses=False),
        qw.Bounds(max_att=2, max_mom=1),
        qw.Bounds(dups=True, redeliver=True, lost=True, aging=True, max_mom=0),
    ],
    ids=["edits", "retry", "messages"],
)
def test_queue_event_histories_show_no_fault_in_the_handler_within_bounds(
    bounds: qw.Bounds,
) -> None:
    report = search(qw.Queue(bounds), liveness=True, max_length=13)
    assert report.states > 1000
    assert report.found == {}


@pytest.mark.parametrize(
    "fault", planted.FAULTS[1:], ids=[f.name for f in planted.FAULTS[1:]]
)
def test_queue_event_histories_catch_the_planted_fault(fault: planted.Planted) -> None:
    reducer = planted.load(fault)
    assert reducer.planted_source != inspect.getsource(planted.product)
    queue = qw.Queue(fault.bounds, reducer)
    report = search(queue, stop_at=fault.catches[0], liveness=True)
    assert fault.catches[0] in report.found, sorted(report.found)


def test_queue_event_histories_a_planted_text_that_is_gone_fails_the_load() -> None:
    with pytest.raises(ValueError, match="is there 0x"):
        planted.mutated_source("on_consume_asked", "no such text", "")


def test_queue_event_histories_a_seed_gives_the_same_walk() -> None:
    first = walks(qw.Queue(SHORT), seed=2055, count=40, length=30)
    again = walks(qw.Queue(SHORT), seed=2055, count=40, length=30)
    assert first == again
    assert first[1] > 200


def test_queue_event_histories_for_the_bus_start_with_the_reopen() -> None:
    assert [p.name.split("_", 1)[1].removesuffix(".json") for p in HISTORY_FILES] == [
        name for name, _ in bus.WAYS
    ]
    assert bus.WAYS[0][0] == KNOWN.name


@pytest.mark.parametrize("path", HISTORY_FILES, ids=[p.stem for p in HISTORY_FILES])
def test_queue_event_histories_for_the_bus_can_be_sent(path: bus.Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    commands = [s for s in data["steps"] if "command" in s]
    assert data["synthetic"] is True
    assert commands
    assert commands[0]["command"]["event"]["kind"] == "lease_asked"
    for step in commands:
        assert step["topic"] == bus.command_topic()
        request = ModelPlacerRowRequest.model_validate(step["command"])
        assert request.row.line_key.startswith("synthetic-")


@pytest.mark.parametrize("path", HISTORY_FILES, ids=[p.stem for p in HISTORY_FILES])
def test_queue_event_histories_for_the_bus_show_their_fault(path: bus.Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    name, shows = data["way"], data["faulty_reducer_shows"]
    bounds = bus.WIDER.get(name, bus.fault_of(name).bounds)
    reducer = planted.load(bus.fault_of(name))
    history = tuple((a, b) for a, b in data["history_found"])
    _, _, faults = bus.run(bounds, history, reducer)
    assert shows in faults
