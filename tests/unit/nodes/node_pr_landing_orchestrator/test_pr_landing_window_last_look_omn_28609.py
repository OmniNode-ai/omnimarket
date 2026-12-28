# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The last look's refusals, each delivered through the real orchestrator (OMN-28609).

The admission here comes from the test's own stored grant. Joined success on the
real road is not shown until the stored grant exists.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_orchestrator.orchestration import mutation_gate
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)

from .test_pr_landing_window_dispatch_omn_28609 import (
    KEY,
    ON,
    Crash,
    World,
    granted_command,
    to_the_arm,
    writes_of,
)


@pytest.fixture
def _ordinary_merge_lane() -> None:
    """These run the contract as shipped, ``windowed``."""


def during_mark(world: World, step: Any) -> None:
    inner = world.store.compare_and_set_guarded

    def guarded(*args: Any, **kwargs: Any) -> bool:
        landed = inner(*args, **kwargs)
        step()
        return landed

    world.store.compare_and_set_guarded = guarded


def record_gone(world: World) -> None:
    world.setting = None


def lose_settling(world: World, *, committed: bool) -> None:
    inner = world.store.compare_and_set

    def lose(key: str, expected: int, new: int, payload: str) -> bool:
        if '"state":"unsent"' in payload:
            world.store.compare_and_set = inner
            if committed:
                inner(key, expected, new, payload)
            raise OSError("the answer of the write is lost")
        return inner(key, expected, new, payload)

    world.store.compare_and_set = lose


async def test_dispatch_requires_one_exact_current_grant_record_gone_until_later() -> (
    None
):
    """The row ends unsent; the reply is remembered and settled when the record returns."""
    world = World()
    command = await granted_command(world)
    during_mark(world, lambda: record_gone(world))
    reply = await world.run_effect(command)
    assert (reply.reason.value, reply.detail) == (
        "window_refused",
        "write_outside_window",
    )
    assert world.window_row().state.value == "unsent"
    await world.deliver(reply)
    member = world.row().window
    assert member is not None
    assert (member.answered, member.outcome) == (True, None)
    world.setting = ON
    await world.deliver(reply)
    member = world.row().window
    assert member is not None
    assert member.outcome == "unsent"
    assert world.merges == []


@pytest.mark.parametrize(
    ("committed", "state", "outcome"),
    [(True, "unsent", "unsent"), (False, "may_be_sent", None)],
)
async def test_dispatch_requires_one_exact_current_grant_settling_write_lost(
    committed: bool, state: str, outcome: str | None
) -> None:
    """A committed settling write ends the dispatch; an uncommitted one waits."""
    world = World()
    command = await granted_command(world)
    during_mark(world, lambda: record_gone(world))
    lose_settling(world, committed=committed)
    reply = await world.run_effect(command)
    world.setting = ON
    assert world.window_row().state.value == state
    await world.deliver(reply)
    member = world.row().window
    assert member is not None
    assert member.outcome == outcome
    assert world.merges == []


async def test_dispatch_requires_one_exact_current_grant_death_before_last_look() -> (
    None
):
    world = World()
    command = await granted_command(world)

    def die() -> None:
        raise Crash

    during_mark(world, die)
    with pytest.raises(Crash):
        await world.run_effect(command)
    assert world.window_row().state.value == "may_be_sent"
    reply = await world.run_effect(command)
    assert reply.detail == "not_mine"
    assert world.merges == []


async def test_dispatch_requires_one_exact_current_grant_policy_still_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The base leaves the served bases after the command was issued."""
    world = World()
    command = await granted_command(world)
    config = load_contract_config()
    changed = type(config)(
        **{
            **{n: getattr(config, n) for n in config.__dataclass_fields__},
            "served_base_refs": frozenset({"main"}),
        }
    )
    monkeypatch.setattr(mutation_gate, "load_contract_config", lambda: changed)
    reply = await world.run_effect(command)
    assert reply.detail == "gate_refused"
    assert world.merges == []


async def test_dispatch_requires_one_exact_current_grant_unnumbered_merge_settles() -> (
    None
):
    """The orchestrator is unchanged: its ordinary arm is refused at the send."""
    world = World(setting=None)
    (command,) = writes_of(await to_the_arm(world))
    assert command.window_number is None
    reply = await world.run_effect(command)
    assert (reply.reason.value, reply.detail) == (
        "window_refused",
        "write_outside_window",
    )
    await world.deliver(reply)
    assert world.writes == []
    assert world.row().effect_in_flight is None


async def test_dispatch_requires_one_exact_current_grant_row_judged_again() -> None:
    """The real reader, the bound command, a row that changes: nothing is sent."""
    world = World()
    command = await granted_command(world)
    assert command.goal_binding is not None

    def hold() -> None:
        payload, version = world.state[KEY]
        stored = json.loads(payload)
        stored["goal"]["verdict"] = "held"
        world.state[KEY] = (json.dumps(stored), version + 1)

    world.on_facts, world.on_facts_at = hold, 2
    reply = await world.run_effect(command)
    assert (reply.reason.value, reply.detail) == ("gate_withheld", "goal_held")
    assert world.writes == []
    assert world.window_row().state.value == "unsent"
