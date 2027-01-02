# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Merge rounds: ledger, count, clean-up and result agree per change (OMN-28672).

The real orchestrator runs with stand-ins for merge, read, ledger store and
clean-up (``tests.helpers.pr_sweep_conclusion_world``). Expected answers are
written by hand. Repository names and numbers are invented.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.nodes.node_pr_lifecycle_orchestrator import consumer
from tests.helpers import pr_sweep_conclusion_world as world_module
from tests.helpers.pr_sweep_conclusion_world import (
    OTHER_REPO,
    REPO,
    Change,
    World,
    assert_round,
    ledger_merged,
    read_batch_size,
    refs_in,
    result_file,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "state"
    monkeypatch.setenv("ONEX_STATE_DIR", str(path))
    return path


def queued(number: int, **kwargs: Any) -> Change:
    return Change(number, state="OPEN", merged_at=None, **kwargs)


def unread(number: int, **kwargs: Any) -> Change:
    return Change(number, read_missing=True, **kwargs)


def mixed() -> list[Change]:
    return [
        Change(1),
        Change(2, action="held"),
        Change(3, action="failed", error="invented"),
        queued(4),
        Change(5, withheld_by_arm_gate=True),
        unread(6),
        Change(7, raises=True),
    ]


async def test_one_merged_change_does_not_conclude_the_round(state_dir: Path) -> None:
    round_ = await World(mixed()).run()

    assert_round(round_, {(REPO, 1)})
    assert (REPO, 6) in round_.not_confirmed()
    assert (REPO, 1) not in round_.not_confirmed()


@pytest.mark.parametrize(
    "action", ["merged_now", "enqueued", "already_queued", "auto_merge_armed"]
)
async def test_a_result_that_may_have_merged_is_confirmed_by_the_read(
    action: str, state_dir: Path
) -> None:
    round_ = await World([Change(1, action=action)]).run()

    assert_round(round_, {(REPO, 1)})
    assert round_.not_confirmed() == set()


@pytest.mark.parametrize(
    "change",
    [
        queued(1),
        queued(1, action="auto_merge_armed"),
        Change(1, state="CLOSED", merged_at=None),
        Change(1, read_target="release"),
        Change(1, base_ref=""),
        Change(1, read_target=None),
        Change(1, read_repo=OTHER_REPO),
        Change(1, read_number=2),
        Change(1, merged_at=None),
        Change(1, merged_at="2030-01-02T03:04:05"),
        Change(1, state="OPEN", merged_at=""),
        Change(1, node_id=None),
        Change(1, action="held"),
        Change(1, action="disarmed"),
        Change(1, action="capped"),
        Change(1, action="failed", error="invented"),
        Change(1, raises=True),
        Change(1, answers_as=(OTHER_REPO, 1)),
        Change(1, answers_as=(REPO, 2)),
    ],
    ids=lambda c: "-".join(
        f"{name}={value}"
        for name, value in vars(c).items()
        if value != getattr(Change(1), name)
    ),
)
async def test_an_unconfirmed_change_is_not_concluded_counted_or_cleaned(
    change: Change, state_dir: Path
) -> None:
    round_ = await World([change]).run()

    assert_round(round_, set())


async def test_the_read_comes_after_every_merge_call_and_asks_only_who_may_have_merged(
    state_dir: Path,
) -> None:
    world = World(mixed())
    await world.run()

    events = world.trace.events
    assert "read" in events
    assert "merge" not in events[events.index("read") :]
    asked = sorted(node_id for call in world.trace.read_calls for node_id in call)
    assert asked == ["PR_widget_1", "PR_widget_4", "PR_widget_6"]


async def test_preview_merges_reads_concludes_and_cleans_nothing(
    state_dir: Path,
) -> None:
    world = World([Change(1), Change(2)])
    round_ = await world.run(dry_run=True)

    assert world.trace.merge_calls == []
    assert world.trace.read_calls == []
    assert_round(round_, set())


async def test_result_file_says_the_same_as_the_returned_result(
    state_dir: Path,
) -> None:
    round_ = await World([Change(1), unread(2)]).run()

    assert_round(round_, {(REPO, 1)})
    assert round_.not_confirmed() == {(REPO, 2)}
    payload = round_.result_file(state_dir)
    assert payload["prs_merged"] == 1
    assert refs_in(payload) == {(REPO, 2)}


async def test_an_empty_last_pass_wipes_out_neither_count_nor_unconfirmed(
    state_dir: Path,
) -> None:
    world = World([Change(1), unread(2)], [])
    round_ = await world.run()

    assert world.pass_index == 2
    assert round_.result.prs_merged == 1
    assert round_.not_confirmed() == {(REPO, 2)}
    payload = round_.result_file(state_dir)
    assert payload["prs_merged"] == 1
    assert refs_in(payload) == {(REPO, 2)}


@pytest.mark.parametrize("explosion", [RuntimeError, KeyboardInterrupt])
async def test_a_failing_later_pass_keeps_what_the_earlier_pass_found(
    explosion: type[BaseException], state_dir: Path
) -> None:
    class Outside(BaseException):
        """Escapes the FSM's own except clause."""

    world = World([Change(1), unread(2)], [])
    world.explode_on_pass = 2
    world.explosion = RuntimeError if explosion is RuntimeError else Outside
    orchestrator = world.build()
    command = world.command()

    if explosion is RuntimeError:
        await orchestrator.handle(command)
    else:
        with pytest.raises(Outside):
            await orchestrator.handle(command)

    payload = result_file(state_dir, command.run_id)
    assert payload["final_state"] == "FAILED"
    assert payload["prs_merged"] == 1
    assert refs_in(payload) == {(REPO, 2)}


async def test_completed_event_carries_count_and_unconfirmed_of_all_passes(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World([Change(1), unread(2)], [])

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(
        world_module.orchestrator_module,
        "HandlerPrLifecycleOrchestrator",
        lambda event_bus, **_: world.build(event_bus=event_bus),
    )
    monkeypatch.setattr(world_module.orchestrator_module.asyncio, "sleep", no_sleep)

    payload = await consumer._invoke_pr_lifecycle(
        consumer._parse_command(
            {
                "correlation_id": str(uuid4()),
                "run_id": "round-completed-event",
                "merge_only": True,
            }
        )
    )

    assert world.pass_index == 2
    assert payload["prs_merged"] == 1
    assert refs_in(payload) == {(REPO, 2)}


@pytest.mark.parametrize(
    ("change", "extra", "passes"),
    [
        (queued(1, action="merged_now"), {}, 2),
        (queued(1, action="enqueued"), {}, 2),
        (queued(1, action="auto_merge_armed"), {}, 2),
        (queued(1, action="already_queued"), {}, 1),
        (Change(1, action="already_queued"), {}, 1),
        (queued(1, action="held"), {}, 1),
        (queued(1, action="failed", error="invented"), {}, 1),
        (queued(1, withheld_by_arm_gate=True), {}, 1),
        (queued(1), {"merge_wave_cap": 0}, 1),
        (queued(1, raises=True), {}, 1),
    ],
    ids=[
        "merged_now",
        "enqueued",
        "auto_merge_armed",
        "already_queued",
        "already_queued_confirmed",
        "held",
        "failed",
        "disarmed",
        "capped",
        "raised",
    ],
)
async def test_the_loop_goes_on_by_the_current_pass_own_results(
    change: Change, extra: dict[str, Any], passes: int, state_dir: Path
) -> None:
    """No inventory count, repair or verification: only the merge step's results."""
    world = World([change], [change], inventory_total=0)
    world.not_done_after_last = True

    await world.run(**extra)

    assert world.pass_index == passes


async def test_an_earlier_confirmation_does_not_keep_the_loop_going(
    state_dir: Path,
) -> None:
    stuck = queued(2, action="already_queued")
    world = World([Change(1)], [stuck], [stuck], inventory_total=0)
    world.not_done_after_last = True

    await world.run()

    assert world.pass_index == 2


async def test_a_pass_without_a_merge_step_does_not_inherit_movement(
    state_dir: Path,
) -> None:
    world = World([Change(1)], [], [Change(3)], inventory_total=0)
    world.not_done_after_last = True

    await world.run()

    assert world.pass_index == 2


async def test_the_same_change_twice_is_merged_confirmed_and_cleaned_once(
    state_dir: Path,
) -> None:
    world = World([Change(1)], duplicate_intents=True)
    round_ = await world.run()

    assert world.trace.merge_calls == [(REPO, 1)]
    assert_round(round_, {(REPO, 1)})


async def test_the_same_number_in_two_repositories_stays_apart(
    state_dir: Path,
) -> None:
    round_ = await World([Change(1), unread(1, repo=OTHER_REPO)]).run()

    assert_round(round_, {(REPO, 1)})
    assert round_.not_confirmed() == {(OTHER_REPO, 1)}


async def test_a_failed_middle_batch_leaves_only_its_own_changes_unread(
    state_dir: Path,
) -> None:
    size = read_batch_size()
    changes = [Change(n) for n in range(1, 2 * size + 21)]
    world = World(changes, fail_read_calls=(2,))
    round_ = await world.run()

    calls = world.trace.read_calls
    assert len(calls) == 3
    assert max(len(call) for call in calls) <= size
    lost = {(REPO, int(node_id.rsplit("_", 1)[-1])) for node_id in calls[1]}
    assert_round(round_, {c.key for c in changes} - lost)
    assert round_.not_confirmed() == lost


async def test_the_merge_step_returns_one_line_per_candidate(
    state_dir: Path,
) -> None:
    changes = [
        Change(1, answers_as=(OTHER_REPO, 1)),
        Change(2, action="held"),
        Change(3, withheld_by_arm_gate=True),
        Change(4, raises=True),
        Change(5, action="enqueued"),
        Change(6, action="failed", error="invented"),
        Change(7),
    ]
    world = World(changes)
    orchestrator = world.build()
    inventory = await orchestrator._call_inventory()

    result = await orchestrator._call_merge_fanout(
        correlation_id=uuid4(),
        prs_to_merge=world.records(),
        dry_run=False,
        inv_result=inventory,
        policy=world_module.orchestrator_module.ModelArmGatePolicy(wave_cap=5),
    )

    lines = getattr(result, "outcomes", None)
    assert lines is not None, "the merge step names no change"
    assert sorted((o.repo, o.pr_number) for o in lines) == [c.key for c in changes]
    assert {o.pr_number: o.action.value for o in lines} == {
        1: "failed",
        2: "held",
        3: "disarmed",
        4: "raised",
        5: "enqueued",
        6: "failed",
        7: "capped",
    }
    by_number = {o.pr_number: o for o in lines}
    assert by_number[5].node_id == "PR_widget_5"
    assert by_number[5].target_branch == "trunk"


class _NoCommentAdapter:
    """A fake GitHub adapter whose enqueue works and whose comment does not."""

    async def merge_pr(self, repo: str, pr_number: int, use_merge_queue: bool) -> Any:
        from omnimarket.nodes.node_pr_lifecycle_merge_effect.models.model_merge_receipt import (
            ModelPrMergeReceipt,
        )

        return ModelPrMergeReceipt(
            node_id=f"PR_widget_{pr_number}", action="enqueued", detail="queued"
        )

    async def post_pr_comment(self, repo: str, pr_number: int, body: str) -> None:
        raise RuntimeError("invented comment failure")


async def test_a_failed_comment_after_enqueue_still_gets_its_confirmation(
    state_dir: Path,
) -> None:
    from omnimarket.nodes.node_pr_lifecycle_merge_effect.handlers.handler_pr_lifecycle_merge import (
        HandlerPrLifecycleMerge,
    )

    world = World(
        [Change(1)],
        merge=HandlerPrLifecycleMerge(github_adapter=_NoCommentAdapter()),
    )
    # The read stand-in says merged only after a merge call was recorded.
    world.trace.merge_calls.append(("", 0))
    orchestrator = world.build()
    command = world.command()
    result = await orchestrator.handle(command)

    assert ledger_merged(orchestrator, command.run_id) == {(REPO, 1)}
    assert result.prs_merged == 1
    assert world.trace.prunes == [(REPO, 1)]
