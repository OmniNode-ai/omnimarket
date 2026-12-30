# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Further wrong versions of the window settlement, each with a case that refuses it (OMN-28719).

Same world as the settlement checks: the real orchestrator and writing part over
a stand-in source host.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.github_landing.github_landing_requests import pull_request_request
from omnimarket.models.pr_landing_window.enum_pr_landing_window_event import (
    EnumPrLandingWindowEvent,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_state import (
    EnumPrLandingWindowState,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.handler_pr_landing_github import (
    HandlerPrLandingGithubEffect,
    window_step,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers.handler_pr_landing_orchestrator import (
    window_settle_due,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubCompletedIngress,
)

from ._builders import QUOTA
from .landing_window_settle_world import (
    HEADS,
    KEPT_KEY,
    ROW_KEY,
    A,
    B,
    Duo,
    merges_in,
    reasons_of,
    run_now,
    settle_command,
    settles_in,
    the_settle,
)
from .test_pr_landing_window_dispatch_omn_28609 import COMMIT, REPO
from .test_pr_landing_window_settles_omn_28719 import settling

RECORD_KEY = f"landing_window|dispatch|{REPO}|1"


async def opens_later(world: Duo) -> None:
    """A later ordinary reconcile of B opens window 2, and B merges once."""
    merged = len(world.merges)
    # Past the last pass, and still before the grant of this world expires.
    emitted, _ = await world.reconcile_pass(B, 13)
    (command,) = merges_in(emitted)
    assert command.window_number == 2
    await world.deliver(await world.run_effect(command))
    assert world.stored()["window_number"] == 2
    assert len(world.merges) == merged + 1


@pytest.fixture
def _ordinary_merge_lane() -> None:
    """These run the contract as shipped, ``windowed``."""


def settle_answer(pr: int, correlation_id: Any) -> ModelPrLandingGithubCompletedIngress:
    return ModelPrLandingGithubCompletedIngress.model_validate(
        {
            "correlation_id": str(correlation_id),
            "operation": "settle_window",
            "mode": "enforce",
            "repository": REPO,
            "pr_number": pr,
            "head_sha": HEADS[pr],
            "requests": (pull_request_request(REPO, pr),),
            "http_statuses": (200,),
            "not_modified": False,
            "etag": None,
            "check_runs": (),
            "required_contexts": None,
            "pr_state": None,
            "quota": QUOTA,
        }
    )


def mutations(world: Duo) -> int:
    return sum("mutation" in json.dumps(r.body) for r in world.sent)


@pytest.mark.parametrize("state", ["open", "closed"])
async def test_window_settlement_case_an_unmerged_change_with_a_commit_is_not_merged(
    state: str,
) -> None:
    """The source host names a trial merge commit on a change that is not merged."""
    world = Duo()
    await world.die("uncertain")
    world.shows = {"merged": False, "state": state, "merge_commit_sha": COMMIT}
    stored = world.store.load(ROW_KEY)
    await world.run_settles(await world.grant_b())
    assert world.pull_reads == [(A, None)]
    assert world.store.load(ROW_KEY) == stored


@pytest.mark.parametrize("number", [1, 2])
async def test_window_settlement_case_a_same_number_retry_asks_nothing(
    number: int,
) -> None:
    """Only the next number asks; the same number tried again is another refusal."""
    world = Duo()
    await world.die("uncertain")
    world.grant(B, number)
    emitted = await world.to_the_arm_of(B)
    assert len(settles_in(emitted)) == (1 if number == 2 else 0)
    if number == 1:
        assert reasons_of(emitted) == ["window_not_granted: window_not_open"]


@pytest.mark.parametrize(
    ("offset", "due"), [(-1, False), (0, False), (1, True), (2, False)]
)
async def test_window_settlement_case_only_the_next_number_is_due(
    offset: int, due: bool
) -> None:
    world = Duo()
    await world.die("uncertain")
    row = world.window_row()
    assert window_settle_due(row, row.window_number + offset) is due


async def test_window_settlement_case_answer_to_a_consumed_predecessor_is_dropped() -> (
    None
):
    """No flight, an unmerged consumed row: a settle answer recovers nothing."""
    world = Duo()
    await world.die("consumed")
    world.shows = {"merged": False}
    member = world.member_of(A)
    world.recover_stale_of(A)
    before = world.state[f"{REPO}#{A}"], world.store.load(ROW_KEY)
    assert await world.deliver(settle_answer(A, member.correlation_id)) == []
    assert (world.state[f"{REPO}#{A}"], world.store.load(ROW_KEY)) == before


async def test_window_settlement_case_answer_beside_an_ordinary_flight() -> None:
    world = Duo()
    await world.die("uncertain")
    await world.grant_b()
    await world.reconcile_pass(B, 10)
    before = world.state[f"{REPO}#{B}"], world.store.load(ROW_KEY)
    assert await world.deliver(settle_answer(B, uuid4())) == []
    assert (world.state[f"{REPO}#{B}"], world.store.load(ROW_KEY)) == before


async def test_window_settlement_case_predecessor_recovery_between_two_retries() -> (
    None
):
    world = Duo()
    await world.die("may_be_sent")
    world.shows = {"merged": False}
    sent = mutations(world)
    first = await world.grant_b()
    await world.run_settles(first)
    world.recover_stale_of(A)
    await world.reconcile_pass(A, 10)
    assert world.state_word() == "uncertain"
    again, _ = await world.reconcile_pass(B, 11)
    the_settle(again)
    await world.run_settles(again)
    assert world.state_word() == "uncertain"
    assert merges_in(again) == []
    assert mutations(world) == sent


async def test_window_settlement_case_recovery_moves_the_row_under_a_settle() -> None:
    """The stale settlement loses; the next ordinary pass settles the newer version."""
    world = Duo()
    await world.die("may_be_sent")
    first = await world.grant_b()

    def recover_first(key: str, payload: dict[str, Any]) -> None:
        if payload.get("merge_word") == "observed":
            world.store.before_write = None
            world.recover_stale_of(A)
            run_now(world.reconcile_pass(A, 10))

    world.store.before_write = recover_first
    await world.run_settles(first)
    assert world.state_word() == "uncertain"
    again, _ = await world.reconcile_pass(B, 11)
    await world.run_settles(again)
    assert world.stored()["merge_word"] == "observed"
    await opens_later(world)


async def test_window_settlement_case_a_lost_request_is_asked_again() -> None:
    world = Duo()
    await world.die("uncertain")
    the_settle(await world.grant_b())  # never delivered
    again, _ = await world.reconcile_pass(B, 10)
    assert await world.run_settles(again) == []
    assert world.state_word() == "reconciled"
    await opens_later(world)


@pytest.mark.parametrize(
    "changed", [{"repository": "OmniNode-ai/other"}, {"window_number": 7}]
)
async def test_window_settlement_case_version_fits_but_the_row_is_another(
    changed: dict[str, Any],
) -> None:
    world = Duo()
    await world.die("uncertain")
    world.edit_row(**changed)
    stored = world.store.load(ROW_KEY)
    await world.effect().handle(settle_command(world, window_number=1))
    assert world.pull_reads == []
    assert world.store.load(ROW_KEY) == stored


async def test_window_settlement_case_the_merge_road_is_never_entered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = Duo()
    await world.die("uncertain")
    entered: list[Any] = []

    async def merge_road(*args: Any) -> None:
        entered.append(args)

    monkeypatch.setattr(HandlerPrLandingGithubEffect, "_window_merge", merge_road)
    sent = mutations(world)
    assert await world.effect().handle(settle_command(world)) is None
    assert entered == []
    assert mutations(world) == sent
    assert world.state_word() == "reconciled"


async def test_window_settlement_case_the_last_look_loses_and_nothing_changes() -> None:
    world = Duo()
    command = await world.command_of(A, 1)
    world.during_policy_read[world.policy_reads + 2] = settling(world)
    await world.effect().handle(command)
    assert world.hook_errors == []
    assert mutations(world) == 0
    assert world.stored()["merge_word"] == "observed"


async def test_window_settlement_case_the_successor_opens_before_the_sender_rereads() -> (
    None
):
    world = Duo()
    command = await world.command_of(A, 1)

    async def settle_and_open_the_successor() -> None:
        await settling(world)()
        successor = await world.command_of(B, 2)
        await world.deliver(await world.run_effect(successor))

    world.during_merge = settle_and_open_the_successor
    result = await world.effect().handle(command)
    assert world.hook_errors == []
    assert result is not None
    assert result.model_dump().get("reason") is None, "its own end is accepted"
    assert world.stored()["window_number"] == 2
    assert world.stored(KEPT_KEY)["merge_word"] == "observed"
    assert world.stored(KEPT_KEY)["merge_commit_sha"] == COMMIT


async def test_window_settlement_case_consumed_is_not_closed_and_still_blocks() -> None:
    world = Duo()
    await world.die("consumed")
    world.shows = {"merged": False}
    assert (
        window_step(EnumPrLandingWindowState.CONSUMED, EnumPrLandingWindowEvent.CLOSE)
        is None
    )
    emitted = await world.grant_b()
    assert merges_in(emitted) == []
    assert world.state_word() == "consumed"


async def test_window_settlement_case_record_read_before_the_claim_proves_nothing() -> (
    None
):
    """The record read finds nothing, the claim lands, the row read shows consumed."""
    world = Duo()
    await world.die("consumed")
    world.recover_stale_of(A)
    real = world.store.inner.load
    early = True

    def load(key: str) -> Any:
        nonlocal early
        stored = real(key)
        if key == RECORD_KEY and early:
            early = False
            return type(stored)(payload=None, version=0)
        return stored

    world.store.inner.load = load
    await world.reconcile_pass(A, 10)
    assert early is False, "the record was never read"
    assert world.member_of(A).outcome not in ("unsent", "refused")
    assert world.state_word() == "consumed"
