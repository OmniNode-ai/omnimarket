# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An unsettled window settles when its change is seen merged (OMN-28719).

``observed``: a next number refused on an unsettled row asks once; the writing
part reads the earlier change once and writes only on a read that fits.
``one_write``: the settlement changes nothing on the source host, writes at most
once and never touches a later window.
``answered_or_observed``: the stored row says which way the merge was learned.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from omnimarket.github_landing.github_landing_requests import pull_request_request
from omnimarket.models.pr_landing_window.enum_pr_landing_window_event import (
    EnumPrLandingWindowEvent,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_state import (
    EnumPrLandingWindowState,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.handler_pr_landing_github import (
    window_step,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubCompletedIngress,
    ModelPrLandingGithubFailedIngress,
)

from ._builders import QUOTA
from .landing_window_settle_world import (
    HEADS,
    KEPT_KEY,
    ROW_KEY,
    UNSETTLED_STATES,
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

OTHER_SHA = "9" * 40


@pytest.fixture
def _ordinary_merge_lane() -> None:
    """These run the contract as shipped, ``windowed``."""


def assert_refused_naming(emitted: list[Any], state: str) -> None:
    (reason,) = reasons_of(emitted)
    assert reason.startswith("window_not_granted: earlier_window_not_settled")
    for part in (state, str(A), HEADS[A]):
        assert part in reason, f"the refusal does not name {part}: {reason}"


async def opens_b(world: Duo, merges_before: int) -> None:
    """ONLY a reconcile of the unchanged B opens window 2, and B merges once."""
    emitted, reads = await world.reconcile_pass(B, 10)
    assert [r.etag for r in reads] == [None] * len(reads)
    assert reads, "the unchanged change was not read again"
    assert len(merges_in(emitted)) == 1, f"no window 2: {reasons_of(emitted)}"
    (command,) = merges_in(emitted)
    assert command.window_number == 2
    await world.deliver(await world.run_effect(command))
    assert world.stored()["window_number"] == 2
    assert len(world.merges) == merges_before + 1


@pytest.mark.parametrize(
    ("point", "state", "merges"),
    [
        ("consumed", "consumed", 0),
        ("may_be_sent", "may_be_sent", 1),
        ("answered", "may_be_sent", 1),
        ("uncertain", "uncertain", 1),
    ],
)
async def test_landing_window_settles_observed_after_the_sender_died(
    point: str, state: str, merges: int
) -> None:
    """No leg of the earlier change follows its death."""
    world = Duo()
    await world.die(point)
    assert (world.state_word(), len(world.merges)) == (state, merges)

    first = await world.grant_b()
    assert_refused_naming(first, state)
    assert merges_in(first) == []
    settle = the_settle(first)
    assert (settle.repository, settle.window_number) == (REPO, 1)
    assert settle.window_row_version == world.version()
    assert world.row_of(B).effect_in_flight is None, "the workflow keeps no flight"
    assert world.row_of(B).pr_state_etag is None
    assert world.row_of(B).head_checks_etag is None

    writes = len(world.store.writes)
    before_a = world.row_of(A)
    assert await world.run_settles(first) == [], "settle answers nothing"
    assert world.pull_reads == [(A, None)], "one unconditional read of the earlier one"
    assert len(world.store.writes) == writes + 1
    stored = world.stored()
    assert (stored["state"], stored["merge_word"], stored["merge_commit_sha"]) == (
        "reconciled",
        "observed",
        COMMIT,
    )
    assert (stored["pr_number"], stored["head_sha"], stored["base_ref"]) == (
        A,
        HEADS[A],
        "dev",
    )
    assert world.row_of(A) == before_a
    assert len(world.merges) == merges, "settling sends nothing"
    await opens_b(world, merges)


async def test_landing_window_settles_observed_with_a_terminal_predecessor() -> None:
    world = Duo()
    await world.die("may_be_sent")
    await world.merged_observed(A)
    first = await world.grant_b()
    assert await world.run_settles(first) == []
    assert world.state_word() == "reconciled"
    await opens_b(world, 1)


@pytest.mark.parametrize("point", ["consumed", "may_be_sent", "uncertain"])
async def test_landing_window_settles_observed_nothing_while_the_change_is_open(
    point: str,
) -> None:
    world = Duo()
    await world.die(point)
    world.shows = {"merged": False}
    state, sent = world.state_word(), len(world.merges)
    stored = world.store.load(ROW_KEY)
    emitted = await world.grant_b()
    refused = 0
    for minutes in (10, 11, 12, 13):
        if reasons_of(emitted):
            refused += 1
            assert_refused_naming(emitted, state)
        assert len(settles_in(emitted)) == len(reasons_of(emitted)), "once per refusal"
        assert merges_in(emitted) == []
        assert await world.run_settles(emitted) == []
        emitted, _ = await world.reconcile_pass(B, minutes)
    assert refused > 1, "a later pass asked again"
    assert world.store.load(ROW_KEY) == stored
    assert len(world.merges) == sent


READINGS: dict[str, dict[str, Any]] = {
    "another_head": {"merged": True, "head": {"sha": OTHER_SHA}},
    "another_node_id": {"merged": True, "node_id": "PR_other"},
    "another_base": {"merged": True, "base": {"ref": "main"}},
    "another_number": {"merged": True, "number": B},
    "no_commit": {"merged": True, "merge_commit_sha": None},
    "short_commit": {"merged": True, "merge_commit_sha": "abc123"},
    "closed_unmerged": {"merged": False, "state": "closed"},
    "unreadable": {"merged": None, "head": None, "base": None},
}


@pytest.mark.parametrize("reading", [*READINGS, "no_answer"])
async def test_landing_window_settles_observed_only_on_a_read_that_fits(
    reading: str,
) -> None:
    world = Duo()
    await world.die("uncertain")
    if reading == "no_answer":
        world.read_fails = True
    else:
        world.shows = READINGS[reading]
    stored = world.store.load(ROW_KEY)
    first = await world.grant_b()
    the_settle(first)
    assert await world.run_settles(first) == []
    assert world.pull_reads == [(A, None)]
    assert world.store.load(ROW_KEY) == stored
    emitted, _ = await world.reconcile_pass(B, 10)
    assert merges_in(emitted) == []
    assert_refused_naming(emitted, "uncertain")


@pytest.mark.parametrize("state", ["consumed", "may_be_sent"])
async def test_landing_window_settles_observed_never_another_head_from_a_marked_row(
    state: str,
) -> None:
    world = Duo()
    await world.die(state)
    world.shows = READINGS["another_head"]
    stored = world.store.load(ROW_KEY)
    first = await world.grant_b()
    the_settle(first)
    await world.run_settles(first)
    assert world.store.load(ROW_KEY) == stored


@pytest.mark.parametrize("fact", ["pr_number", "head_sha", "base_ref"])
async def test_landing_window_settles_observed_never_a_row_missing_a_fact(
    fact: str,
) -> None:
    world = Duo()
    await world.die("uncertain")
    assert fact in world.stored(), "the claim writes the fact"
    world.edit_row(**{fact: None})
    stored = world.store.load(ROW_KEY)
    emitted = await world.grant_b()
    await world.run_settles(emitted)
    assert world.store.load(ROW_KEY) == stored
    assert merges_in((await world.reconcile_pass(B, 10))[0]) == []


async def test_landing_window_settles_observed_no_ask_for_an_open_row() -> None:
    world = Duo()
    await world.die("uncertain")
    world.edit_row(state="open")
    emitted = await world.grant_b()
    assert reasons_of(emitted) == ["window_not_granted: earlier_window_not_settled"]
    assert settles_in(emitted) == []


async def test_landing_window_settles_observed_no_ask_for_a_number_further_on() -> None:
    world = Duo()
    await world.die("uncertain")
    world.grant(B, 3)
    emitted = await world.to_the_arm_of(B)
    assert reasons_of(emitted) == ["window_not_granted: number_not_next"]
    assert settles_in(emitted) == []


async def test_landing_window_settles_observed_no_ask_for_the_same_change_again() -> (
    None
):
    world = Duo()
    await world.die("uncertain")
    world.recover_stale_of(A)
    world.grant(A, 2)
    emitted, _ = await world.reconcile_pass(A, 10)
    assert merges_in(emitted) == []
    assert settles_in(emitted) == []
    assert world.member_of(A).outcome == "uncertain"


@pytest.mark.parametrize("state", ["consumed", "may_be_sent", "uncertain"])
async def test_landing_window_settles_observed_recovery_claims_no_no_send(
    state: str,
) -> None:
    """A cleared flight proves nothing about a sender."""
    world = Duo()
    await world.die(state)
    world.recover_stale_of(A)
    await world.reconcile_pass(A, 10)
    assert world.member_of(A).outcome not in ("unsent", "refused")
    assert world.state_word() == ("consumed" if state == "consumed" else "uncertain")


async def test_landing_window_settles_observed_predecessor_learns_of_it_later() -> None:
    """The kept copy of the settled row tells the earlier change how it ended."""
    world = Duo()
    await world.die("uncertain")
    first = await world.grant_b()
    await world.run_settles(first)
    await opens_b(world, 1)
    world.recover_stale_of(A)
    await world.reconcile_pass(A, 10)
    member = world.member_of(A)
    assert (member.outcome, member.merge_commit_sha) == ("merged", COMMIT)


@pytest.mark.parametrize("state", UNSETTLED_STATES)
def test_landing_window_settles_observed_is_a_step_from_each_unsettled_state(
    state: str,
) -> None:
    assert (
        window_step(
            EnumPrLandingWindowState(state),
            EnumPrLandingWindowEvent("observed_merge"),
        )
        is EnumPrLandingWindowState.RECONCILED
    )


@pytest.mark.parametrize(
    "event", [EnumPrLandingWindowEvent.CLOSE, EnumPrLandingWindowEvent.RECOVER]
)
def test_landing_window_settles_observed_leaves_no_other_way_out_of_consumed(
    event: EnumPrLandingWindowEvent,
) -> None:
    assert window_step(EnumPrLandingWindowState.CONSUMED, event) is None


# --- one write ----------------------------------------------------------------


async def asked(point: str = "uncertain") -> tuple[Duo, Any]:
    world = Duo()
    await world.die(point)
    first = await world.grant_b()
    return world, the_settle(first)


async def test_landing_window_settles_one_write_when_two_run_at_once() -> None:
    world, settle = await asked()
    writes = len(world.store.writes)
    results = await asyncio.gather(
        world.effect().handle(settle), world.effect().handle(settle)
    )
    assert results == [None, None]
    assert len(world.store.writes) == writes + 1
    assert world.state_word() == "reconciled"


async def test_landing_window_settles_one_write_when_delivered_twice() -> None:
    world, settle = await asked()
    writes = len(world.store.writes)
    await world.effect().handle(settle)
    stored = world.store.load(ROW_KEY)
    await world.effect().handle(settle)
    assert world.store.load(ROW_KEY) == stored
    assert len(world.store.writes) == writes + 1


async def test_landing_window_settles_one_write_none_for_an_older_version() -> None:
    world, settle = await asked()
    world.edit_row(reason="written again since it was read")
    stored = world.store.load(ROW_KEY)
    assert await world.effect().handle(settle) is None
    assert world.store.load(ROW_KEY) == stored


async def test_landing_window_settles_one_write_never_touches_the_successor() -> None:
    world, settle = await asked()
    await world.effect().handle(settle)
    await opens_b(world, 1)
    row, kept = world.store.load(ROW_KEY), world.store.load(KEPT_KEY)
    writes = len(world.store.writes)
    await world.effect().handle(settle)
    await world.effect().handle(
        settle.model_copy(update={"window_row_version": world.version()})
    )
    assert world.store.load(ROW_KEY) == row
    assert world.store.load(KEPT_KEY) == kept
    assert len(world.store.writes) == writes


@pytest.mark.parametrize("point", ["consumed", "may_be_sent", "uncertain"])
async def test_landing_window_settles_one_write_sends_no_change(point: str) -> None:
    world, settle = await asked(point)
    sent = len(world.sent)
    await world.effect().handle(settle)
    new = world.sent[sent:]
    assert [r.method for r in new] == ["GET"]
    assert world.state_word() == "reconciled"


async def test_landing_window_settles_one_write_dry_run_does_nothing() -> None:
    world, settle = await asked()
    sent, stored = len(world.sent), world.store.load(ROW_KEY)
    dry = settle.model_copy(update={"mode": type(settle.mode)("dry_run")})
    assert await world.effect().handle(dry) is None
    assert len(world.sent) == sent
    assert world.store.load(ROW_KEY) == stored


@pytest.mark.parametrize("kind", ["completed", "failed"])
async def test_landing_window_settles_one_write_an_answer_is_dropped_first(
    kind: str,
) -> None:
    """An older build's answer must not start the earlier change's recovery."""
    world, settle = await asked("consumed")
    member = world.member_of(A)
    world.recover_stale_of(A)
    old = settle.model_copy(
        update={
            "pr_number": A,
            "head_sha": HEADS[A],
            "correlation_id": member.correlation_id,
        }
    )
    planned = (pull_request_request(REPO, A),)
    reply: Any = ModelPrLandingGithubCompletedIngress.model_validate(
        {
            "correlation_id": old.correlation_id,
            "operation": old.operation,
            "mode": old.mode,
            "repository": old.repository,
            "pr_number": old.pr_number,
            "head_sha": old.head_sha,
            "requests": planned,
            "http_statuses": (200,),
            "not_modified": False,
            "etag": None,
            "check_runs": (),
            "required_contexts": None,
            "pr_state": None,
            "quota": QUOTA,
        }
    )
    if kind == "failed":
        reply = ModelPrLandingGithubFailedIngress.model_validate(
            {
                **ModelPrLandingGithubCompletedIngress.model_dump(
                    reply,
                    include={
                        "correlation_id",
                        "operation",
                        "mode",
                        "repository",
                        "pr_number",
                        "head_sha",
                    },
                ),
                "reason": "window_refused",
                "detail": "store_unreadable",
                "http_status": None,
                "retry_after_seconds": None,
                "pr_state": None,
                "quota": None,
            }
        )
    before = world.state[f"{REPO}#{A}"], world.store.load(ROW_KEY)
    assert await world.deliver(reply) == []
    assert (world.state[f"{REPO}#{A}"], world.store.load(ROW_KEY)) == before


# --- answered or observed -----------------------------------------------------


async def test_landing_window_settles_answered_or_observed_answered_merge() -> None:
    world = Duo()
    command = await world.command_of(A, 1)
    await world.effect().handle(command)
    stored = world.stored()
    assert (stored["state"], stored.get("merge_word")) == ("reconciled", "answered")


async def test_landing_window_settles_answered_or_observed_unusable_answer() -> None:
    world = Duo()
    command = await world.command_of(A, 1)
    world.answer = "lost"
    await world.effect().handle(command)
    stored = world.stored()
    assert (stored["state"], stored.get("merge_word")) == ("reconciled", "observed")
    assert len(world.merges) == 1


@pytest.mark.parametrize("reading", ["another_node_id", "another_base"])
async def test_landing_window_settles_answered_or_observed_read_back_that_does_not_fit(
    reading: str,
) -> None:
    world = Duo()
    command = await world.command_of(A, 1)
    world.answer = "lost"
    world.shows = READINGS[reading]
    await world.effect().handle(command)
    stored = world.stored()
    assert (stored["state"], stored.get("merge_word")) == ("uncertain", None)
    assert stored.get("merge_commit_sha") is None
    assert len(world.merges) == 1


def settling(world: Duo) -> Any:
    async def run() -> None:
        assert await world.effect().handle(settle_command(world)) is None

    return run


@pytest.mark.parametrize(
    ("when", "merges"),
    [
        ("between_claim_and_mark", 0),
        ("between_mark_and_last_look", 0),
        ("between_send_and_answer", 1),
        ("between_answer_and_ending", 1),
    ],
)
async def test_landing_window_settles_answered_or_observed_beside_a_living_sender(
    when: str, merges: int
) -> None:
    """The observed row stands; the sender overwrites nothing and sends no more."""
    world = Duo()
    command = await world.command_of(A, 1)
    if when == "between_claim_and_mark":
        world.during_policy_read[world.policy_reads + 1] = settling(world)
    elif when == "between_mark_and_last_look":
        world.during_policy_read[world.policy_reads + 2] = settling(world)
    elif when == "between_send_and_answer":
        world.during_merge = settling(world)
    else:

        def at_the_ending(key: str, payload: dict[str, Any]) -> None:
            if payload.get("merge_word") == "answered":
                world.store.before_write = None
                run_now(settling(world)())

        world.store.before_write = at_the_ending
    result = await world.effect().handle(command)
    assert world.hook_errors == [], "the settlement could not run"
    assert result is not None
    stored = world.stored()
    assert (stored["state"], stored.get("merge_word")) == ("reconciled", "observed")
    assert len(world.merges) == merges
    if merges:
        assert result.model_dump().get("reason") is None, "its own end is accepted"
    await world.deliver(await world.run_effect(command))
    assert len(world.merges) == merges


async def test_landing_window_settles_answered_or_observed_ending_written_first() -> (
    None
):
    world = Duo()
    command = await world.command_of(A, 1)
    await world.effect().handle(command)
    stored = world.store.load(ROW_KEY)
    await world.effect().handle(settle_command(world))
    assert world.store.load(ROW_KEY) == stored


@pytest.mark.parametrize(
    ("changed", "accepted"),
    [
        ({}, True),
        ({"dispatch_id": "another"}, False),
        ({"merge_commit_sha": None}, False),
        ({"merge_commit_sha": "abc"}, False),
        ({"head_sha": OTHER_SHA}, False),
        ({"pr_number": B}, False),
        ({"pr_node_id": "PR_other"}, False),
    ],
)
async def test_landing_window_settles_answered_or_observed_late_sender_and_kept_copy(
    changed: dict[str, Any], accepted: bool
) -> None:
    """A later window holds the row before the sender reads its own end again."""
    world = Duo()
    command = await world.command_of(A, 1)

    async def settle_then_move_on() -> None:
        await settling(world)()
        own = {**world.stored(), **changed}
        kept = {k: v for k, v in own.items() if v is not None}
        world.store.put(KEPT_KEY, json.dumps(kept))
        world.store.put(
            ROW_KEY,
            json.dumps(
                {
                    "window_number": 2,
                    "state": "open",
                    "repository": REPO,
                    "pr_node_id": "PR_4202",
                }
            ),
        )

    world.during_merge = settle_then_move_on
    result = await world.effect().handle(command)
    assert world.hook_errors == [], "the settlement could not run"
    assert result is not None
    assert world.stored()["window_number"] == 2
    reason = result.model_dump().get("detail")
    assert (reason != "outcome_uncertain") is accepted, result
    assert len(world.merges) == 1
    kept_now = world.stored(KEPT_KEY)
    assert kept_now.get("merge_word") == "observed"
