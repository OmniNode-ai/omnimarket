# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Make histories from the model's action table and run them through the handler.

``search`` takes every action the world offers, in order of length, and meets
each distinct world once: the reducer and the world keep nothing hidden, so two
equal worlds have equal futures. The first history that shows a fault is
therefore a shortest one. ``walks`` takes longer random histories from a
printed seed and ``shorten`` removes steps until none can be left out.
"""

from __future__ import annotations

import random
import time
from collections import Counter
from typing import NamedTuple

from tests.nodes.node_placer_row_reducer import queue_judge as judge
from tests.nodes.node_placer_row_reducer.queue_world import (
    NEVER_SETTLED,
    Action,
    Queue,
    World,
)


class Found(NamedTuple):
    fault: str
    history: tuple[Action, ...]


class Report(NamedTuple):
    states: int
    steps: int
    length: int  # the longest history fully taken
    complete: bool  # every distinct world within the bounds was met
    kinds: Counter[str]
    found: dict[str, Found]  # first, and so shortest, history per fault
    seconds: float

    def line(self, name: str) -> str:
        return (
            f"{name}: worlds={self.states} steps={self.steps} "
            f"length={self.length} complete={self.complete} "
            f"seconds={self.seconds:.1f} faults={sorted(self.found) or 'none'}"
        )


def search(
    queue: Queue,
    *,
    max_length: int = 200,
    stop_at_first: bool = False,
    stop_at: str | None = None,
    liveness: bool = False,
    split: bool = False,
    budget_seconds: float | None = None,
) -> Report:
    """Every history of the world's actions, shortest first.

    ``budget_seconds`` stops between two lengths, so the answer says how long a
    history was fully taken; the last length may run past the budget."""
    started = time.monotonic()
    start = queue.initial()
    parents: dict[World, tuple[World, Action] | None] = {start: None}
    frontier = [start]
    kinds: Counter[str] = Counter()
    found: dict[str, Found] = {}
    driven: set[tuple[object, ...]] = set()
    steps = 0
    length = 0

    def history(world: World, last: Action) -> tuple[Action, ...]:
        out = [last]
        at = parents[world]
        while at is not None:
            world, action = at
            out.append(action)
            at = parents[world]
        return tuple(reversed(out))

    def note(fault: str, world: World, action: Action) -> bool:
        if fault not in found:
            found[fault] = Found(fault, history(world, action))
        return stop_at_first or fault == stop_at

    while frontier and length < max_length:
        if budget_seconds is not None and time.monotonic() - started > budget_seconds:
            break
        following: list[World] = []
        for world in frontier:
            for action in queue.actions(world):
                variants = [(action, False)]
                if split and world.pending is None:
                    variants.append((action, True))
                for act, hold in variants:
                    step = queue.apply(world, act, hold=hold)
                    if step is None:
                        continue
                    if hold and step.world.pending is None:
                        continue
                    steps += 1
                    kinds[act[0] if not hold else "held_" + act[0]] += 1
                    taken = act if not hold else ("hold:" + act[0], act[1])
                    stops = [note(fault, world, taken) for fault in step.faults]
                    if any(stops):
                        return _report(
                            parents, steps, length + 1, False, kinds, found, started
                        )
                    new = step.world
                    if new in parents:
                        continue
                    parents[new] = (world, taken)
                    following.append(new)
                    if not liveness:
                        continue
                    fault = _stuck(queue, new, driven)
                    if fault is not None and note(fault, world, taken):
                        return _report(
                            parents, steps, length + 1, False, kinds, found, started
                        )
        frontier = following
        length += 1
    return _report(parents, steps, length, not frontier, kinds, found, started)


def _stuck(queue: Queue, world: World, driven: set[tuple[object, ...]]) -> str | None:
    """Complete a fault-free continuation on purpose; name what cannot be done."""
    key = (world.row, world.lapsed, world.slot, len(world.sends))
    if queue.eligible(world) and ("start", key) not in driven:
        driven.add(("start", key))
        if not queue.completion(world)[0]:
            return judge.NEVER_STARTED
    j = queue.stored_receipt(world)
    if j is not None and ("settle", key, world.sends[j]) not in driven:
        driven.add(("settle", key, world.sends[j]))
        if not queue.settlement(world, j)[0]:
            return NEVER_SETTLED
    return None


def _report(
    parents: dict[World, tuple[World, Action] | None],
    steps: int,
    length: int,
    complete: bool,
    kinds: Counter[str],
    found: dict[str, Found],
    started: float,
) -> Report:
    return Report(
        len(parents),
        steps,
        length,
        complete,
        kinds,
        found,
        time.monotonic() - started,
    )


def replay(
    queue: Queue, history: tuple[Action, ...]
) -> tuple[World, list[str], list[Action]]:
    """Run a history; a step the world cannot take is left out."""
    world = queue.initial()
    faults: list[str] = []
    taken: list[Action] = []
    for name, arg in history:
        hold = name.startswith("hold:")
        plain = name.removeprefix("hold:")
        if (plain, arg) not in set(queue.actions(world)):
            continue
        step = queue.apply(world, (plain, arg), hold=hold)
        if step is None:
            continue
        world = step.world
        faults += step.faults
        taken.append((name, arg))
    return world, faults, taken


def shorten(
    queue: Queue, history: tuple[Action, ...], fault: str
) -> tuple[Action, ...]:
    """Leave out every step without which the fault still shows."""
    current = history
    changed = True
    while changed:
        changed = False
        for i in range(len(current) - 1, -1, -1):
            trial = current[:i] + current[i + 1 :]
            _, faults, taken = replay(queue, trial)
            if fault in faults:
                current = tuple(taken)
                changed = True
                break
    return current


def walks(
    queue: Queue, *, seed: int, count: int, length: int
) -> tuple[dict[str, Found], int]:
    """Random longer histories from one seed; (shortened finds, steps taken)."""
    chooser = random.Random(seed)
    found: dict[str, Found] = {}
    steps = 0
    for _ in range(count):
        world = queue.initial()
        history: list[Action] = []
        for _ in range(length):
            offers = list(queue.actions(world))
            if not offers:
                break
            action = chooser.choice(offers)
            hold = world.pending is None and chooser.random() < 0.15
            step = queue.apply(world, action, hold=hold)
            if step is None or (hold and step.world.pending is None):
                continue
            steps += 1
            history.append(("hold:" + action[0], action[1]) if hold else action)
            world = step.world
            new = [f for f in step.faults if f not in found]
            for fault in new:
                short = shorten(queue, tuple(history), fault)
                found[fault] = Found(fault, short)
            if step.faults:
                break
    return found, steps
