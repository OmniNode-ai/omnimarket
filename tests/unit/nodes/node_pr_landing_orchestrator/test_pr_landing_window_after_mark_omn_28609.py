# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A change after the may-be-sent mark, answered through the orchestrator (OMN-28609).

The real orchestrator makes the command and receives the writing part's answer.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from . import test_pr_landing_window_dispatch_omn_28609 as dispatch
from ._builders import FixedGateFacts
from .test_pr_landing_window_dispatch_omn_28609 import (
    World,
    granted_command,
    outcome,
    reconcile,
)
from .test_pr_landing_window_last_look_omn_28609 import during_mark, lose_settling


@pytest.fixture
def _ordinary_merge_lane() -> None:
    """These run the contract as shipped, ``windowed``."""


def tip_moves(world: World, _patch: pytest.MonkeyPatch) -> None:
    world.tip = "d" * 40


def proof_withdrawn(_world: World, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(
        dispatch,
        "passing_gate_facts",
        lambda: FixedGateFacts(lab_heads=("d" * 40,), pass_every_head=False),
    )


def quota_spent(world: World, _patch: pytest.MonkeyPatch) -> None:
    world.quota_left = 1


def row_moves(world: World, _patch: pytest.MonkeyPatch) -> None:
    world.clear_outbox()


@pytest.mark.parametrize("change", [tip_moves, proof_withdrawn, quota_spent, row_moves])
async def test_target_or_admission_changes_before_send_after_mark_answered(
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[World, pytest.MonkeyPatch], None],
) -> None:
    world = World()
    command = await granted_command(world)
    during_mark(world, lambda: change(world, monkeypatch))
    reply = await world.run_effect(command)
    await world.deliver(reply)
    assert world.merges == [], "a merge request entered the transport"
    assert world.window_row().state.value == "unsent"
    assert outcome(world) == "unsent"


async def test_target_or_admission_changes_before_send_after_mark_answered_unwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The answer cannot say unsent; recovery then keeps the outcome uncertain."""
    world = World()
    command = await granted_command(world)
    during_mark(world, lambda: proof_withdrawn(world, monkeypatch))
    lose_settling(world, committed=False)
    reply = await world.run_effect(command)
    await world.deliver(reply)
    assert world.merges == [], "a merge request entered the transport"
    assert world.window_row().state.value == "may_be_sent"
    assert outcome(world) is None
    world.recover_stale()
    await world.deliver(reconcile())
    assert outcome(world) == "uncertain"
    assert world.merges == []
