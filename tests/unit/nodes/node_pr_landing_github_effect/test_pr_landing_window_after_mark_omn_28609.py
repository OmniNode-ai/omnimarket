# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A change after the may-be-sent mark sends nothing and is named (OMN-28609).

Each case changes one fact at a point after the mark and drives the writing part
through ``handle``. The stored reason must name the fact; the general words
``gate_refused``, ``admission_changed`` and ``admission_unread`` name none.
"""

from __future__ import annotations

import asyncio
import builtins
import dataclasses
import io
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from omnimarket.models.pr_landing_window.enum_pr_landing_window_refusal import (
    EnumPrLandingWindowRefusal as Refusal,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    handler_pr_landing_github as handler_module,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers.handler_pr_landing_orchestrator import (
    window_settlement,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    EnumPrLandingFactState,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    PrLandingContractConfigError,
    load_contract_config,
)

from .pr_landing_window_after_mark import (
    FAR,
    UNDER_QUOTA,
    UNREAD,
    WITHHELD,
    Lab,
    arm_action_off,
    arm_dry_run,
    assert_named,
    assert_nothing_entered,
    assert_winners_row,
    assert_withheld,
    cancel_at,
    kill_switch,
    reading,
    take_over,
)
from .test_pr_landing_window_road_omn_28609 import row

OTHER = "d" * 40
PROOF = ("proof", "receipt")
HOLD = ("hold",)
DISPATCH = ("dispatch", "pending", "mutation_not_authorized")
VERSION = ("version", "row", "mark_lost")


@pytest.fixture
def _ordinary_merge_lane() -> None:
    """These run the contract as shipped, ``windowed``."""


@pytest.fixture
def lab(monkeypatch: pytest.MonkeyPatch) -> Lab:
    return Lab(monkeypatch)


def setting(name: str, value: object) -> Callable[[Lab], None]:
    def change(world: Lab) -> None:
        setattr(world, name, value)

    return change


def facts(**over: object) -> Callable[[Lab], None]:
    def change(world: Lab) -> None:
        world.facts_change.update(over)

    return change


def both(*changes: Callable[[Lab], None]) -> Callable[[Lab], None]:
    def change(world: Lab) -> None:
        for one in changes:
            one(world)

    return change


def ledger_freshness_bound() -> timedelta:
    gate = load_contract_config().gate_facts
    assert gate is not None
    return gate.ledger_freshness_bound


def stale_ledger(world: Lab) -> None:
    bound = ledger_freshness_bound()
    newest = world.at() - bound - timedelta(seconds=1)
    world.facts_change["ledger_newest_projected_at"] = newest


def old_judgment(world: Lab) -> None:
    age = load_contract_config().goal_fact_max_age
    assert age is not None
    world.advance(age.total_seconds() + 1)


def move_row(world: Lab) -> None:
    world.store.move_workflow_row()


NO_PROOF = setting("proof_head", None)

# id, the change right after the mark, words of which the stored reason names one,
# the answers the writing part may give.
CHANGES: list[tuple[str, Callable[[Lab], None], tuple[str, ...], frozenset[str]]] = [
    ("proof_withdrawn", NO_PROOF, PROOF, WITHHELD),
    ("proof_other_head", setting("proof_head", OTHER), PROOF, WITHHELD),
    (
        "proof_unread",
        facts(lab_state=EnumPrLandingFactState.UNKNOWN, lab_passes=()),
        (*PROOF, "lab"),
        WITHHELD,
    ),
    (
        "facts_unreadable",
        setting("facts_error", True),
        (*HOLD, *PROOF, "ledger"),
        UNREAD,
    ),
    ("hold_appears", setting("held", True), HOLD, WITHHELD),
    ("holds_unread", facts(holds_state=EnumPrLandingFactState.UNKNOWN), HOLD, WITHHELD),
    ("ledger_stale", stale_ledger, (*HOLD, "ledger"), WITHHELD),
    ("goal_held", setting("goal", "held"), ("goal",), WITHHELD),
    ("goal_gone", setting("goal_gone", True), ("goal",), WITHHELD),
    ("goal_expired", old_judgment, ("goal",), WITHHELD),
    (
        "landing_row_unreadable",
        setting("landing_error", True),
        ("goal", "dispatch", "row"),
        UNREAD,
    ),
    ("dispatch_withdrawn", setting("pending", False), DISPATCH, WITHHELD),
    ("dispatch_unread", setting("pending_error", True), DISPATCH, UNREAD),
    ("kill_switch", setting("config_change", kill_switch), ("kill_switch",), WITHHELD),
    ("mode_dry_run", setting("config_change", arm_dry_run), ("mode",), WITHHELD),
    (
        "policy_off",
        setting("config_change", arm_action_off),
        ("policy", "mutation_not_authorized"),
        WITHHELD,
    ),
    ("head_moved", setting("head", OTHER), ("head",), WITHHELD),
    ("base_renamed", setting("base_ref", "main"), ("base",), WITHHELD),
    ("base_tip_moved", setting("tip", OTHER), ("base",), WITHHELD),
    (
        "base_and_tip_advance_together",
        both(setting("tip", OTHER), setting("base_oid", OTHER)),
        ("base",),
        WITHHELD,
    ),
    ("title_ticket", setting("title", "OMN-2 a change"), ("ticket",), WITHHELD),
    ("draft", setting("draft", True), ("draft",), WITHHELD),
    ("armed", setting("armed", {"mergeMethod": "SQUASH"}), ("armed",), WITHHELD),
    ("queued", setting("queued", True), ("queued",), WITHHELD),
    ("not_clean", setting("merge_state", "UNSTABLE"), ("clean",), WITHHELD),
    ("node_id", setting("node_id", "PR_8"), ("node",), WITHHELD),
    ("pull_request_unreadable", setting("read_errors", {"pull"}), (), UNREAD),
    ("base_tip_unreadable", setting("read_errors", {"branch"}), ("base",), UNREAD),
    # two facts refuse at once: the order in which they are judged
    (
        "first_of_kill_switch_and_proof",
        both(setting("config_change", kill_switch), NO_PROOF),
        ("kill_switch",),
        WITHHELD,
    ),
    ("first_of_proof_and_hold", both(NO_PROOF, setting("held", True)), PROOF, WITHHELD),
    (
        "first_of_head_and_proof",
        both(setting("head", OTHER), NO_PROOF),
        ("head",),
        WITHHELD,
    ),
    ("first_of_proof_and_row_version", both(NO_PROOF, move_row), PROOF, WITHHELD),
]


async def test_target_or_admission_changes_before_send_after_mark_nothing_changes(
    lab: Lab,
) -> None:
    """The control: one request, and the row is reconciled."""
    result = await lab.run()
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert lab.merged_entries == 1
    assert row(lab.store).state.value == "reconciled"


async def assert_unsent_for(lab: Lab, expected: Refusal) -> None:
    result = await lab.run()
    assert_nothing_entered(lab)
    stored = row(lab.store)
    assert stored.state.value == "unsent", stored
    assert stored.reason == expected.value
    assert isinstance(result, ModelPrLandingGithubFailed), result


async def test_target_or_admission_changes_before_send_after_mark_hold_at_gate(
    lab: Lab,
) -> None:
    """The gate must honor a hold added after the first admission snapshot."""

    def add_hold() -> None:
        lab.held = True

    lab.hooks["landing_row"] = add_hold
    await assert_unsent_for(lab, Refusal.HOLDS_PRESENT)


async def test_target_or_admission_changes_before_send_after_mark_base_tip_during_admission(
    lab: Lab,
) -> None:
    """A tip that moves during admission must fail the second branch comparison."""

    def move_tip() -> None:
        lab.tip = OTHER

    lab.hooks["facts"] = move_tip
    await assert_unsent_for(lab, Refusal.MISMATCH_BASE_SHA)


async def test_target_or_admission_changes_before_send_after_mark_holds_unknown(
    lab: Lab,
) -> None:
    """An unread ledger cannot establish that a hold is present."""
    lab.facts_change["holds_state"] = EnumPrLandingFactState.UNKNOWN
    await assert_unsent_for(lab, Refusal.HOLDS_UNREAD)


async def test_target_or_admission_changes_before_send_after_mark_ticket_removed(
    lab: Lab,
) -> None:
    """A title without a ticket leaves the ticket match unreadable."""

    def remove_ticket() -> None:
        lab.title = "a change"

    lab.hooks["mark"] = remove_ticket
    await assert_unsent_for(lab, Refusal.TICKET_UNREAD)


async def test_target_or_admission_changes_before_send_after_mark_quota_blocks_read(
    lab: Lab,
) -> None:
    """Exhausted quota prevents the pull request read from reaching the transport."""
    lab.hooks["mark"] = cache(lab, 0)
    await assert_unsent_for(lab, Refusal.QUOTA_FLOOR)


@pytest.mark.parametrize(
    ("change", "names", "returned"),
    [case[1:] for case in CHANGES],
    ids=[case[0] for case in CHANGES],
)
async def test_target_or_admission_changes_before_send_after_mark(
    lab: Lab,
    change: Callable[[Lab], None],
    names: tuple[str, ...],
    returned: frozenset[str],
) -> None:
    lab.hooks["mark"] = lambda: change(lab)
    result = await lab.run()
    assert_withheld(lab, result, names, returned)


@pytest.mark.parametrize("point", ["pull", "branch", "facts", "landing_row", "pending"])
async def test_target_or_admission_changes_before_send_after_mark_late_past_grant(
    monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    """A read that succeeds after the grant expired."""
    world = Lab(monkeypatch)
    world.setting = world.grant_for(timedelta(seconds=60))
    world.hooks[point] = lambda: world.advance(61)
    result = await world.run()
    assert_withheld(world, result, ("expired",))


async def test_target_or_admission_changes_before_send_after_mark_late_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The facts read takes longer than the ledger bound; the grant still holds."""
    world = Lab(monkeypatch)
    world.setting = world.grant_for(FAR)
    bound = ledger_freshness_bound()
    world.hooks["facts"] = lambda: world.advance(bound.total_seconds() + 1)
    result = await world.run()
    assert_withheld(world, result, (*HOLD, "ledger"))


@pytest.mark.parametrize("point", ["after_landing_row", "after_last_pending"])
async def test_target_or_admission_changes_before_send_after_mark_row_version(
    lab: Lab, point: str
) -> None:
    """The workflow row moves during the reads after the mark."""
    lab.hooks[point] = lambda: move_row(lab)
    result = await lab.run()
    assert_withheld(lab, result, VERSION)


async def test_target_or_admission_changes_before_send_after_mark_expiry_at_final_load(
    lab: Lab,
) -> None:
    """Equality is expired, judged again after the last load of the window row."""
    lab.hooks["final_load"] = setting_pinned(lab, grant_expiry(lab))
    result = await lab.run()
    assert_withheld(lab, result, ("expired",))


def grant_expiry(lab: Lab) -> float:
    assert lab.setting is not None
    assert lab.setting.grant is not None
    return lab.setting.grant.expires_at.timestamp()


def setting_pinned(world: Lab, moment: float) -> Callable[[], None]:
    def pin() -> None:
        world.pinned = moment

    return pin


# --- quota after the mark -----------------------------------------------------

Headers = Callable[[str, dict[str, str]], dict[str, str]]


def on_pull(**over: str) -> Headers:
    def change(kind: str, headers: dict[str, str]) -> dict[str, str]:
        if kind != "pull":
            return headers
        return {**headers, **{f"x-ratelimit-{k}": v for k, v in over.items()}}

    return change


def none_on_pull(kind: str, headers: dict[str, str]) -> dict[str, str]:
    return {} if kind == "pull" else headers


def cache(world: Lab, remaining: int) -> Callable[[], None]:
    def record() -> None:
        part = world.writing_part()
        part.quota_readings.record(reading(part.identity, remaining))

    return record


@pytest.mark.parametrize(
    ("headers", "cached_at", "unread"),
    [
        (on_pull(remaining="1"), None, False),
        (none_on_pull, None, True),
        (on_pull(resource="core"), None, True),
        (none_on_pull, "mark", True),
        (on_pull(remaining="1"), "branch", False),
    ],
    ids=[
        "under_the_floor",
        "no_headers",
        "wrong_resource",
        "healthy_cache_of_another_execution",
        "under_the_floor_then_overwritten",
    ],
)
async def test_target_or_admission_changes_before_send_after_mark_quota(
    lab: Lab, headers: Headers, cached_at: str | None, unread: bool
) -> None:
    lab.headers = headers
    if cached_at is not None:
        lab.hooks[cached_at] = cache(lab, 4000)
    result = await lab.run()
    assert_withheld(lab, result, ("quota",), UNDER_QUOTA)
    reason = row(lab.store).reason
    assert reason is not None
    assert ("quota_unread" in reason) is unread, reason


async def test_target_or_admission_changes_before_send_after_mark_quota_rest_later(
    lab: Lab,
) -> None:
    """A healthy reading of another resource after a healthy GraphQL one."""
    result = await lab.run()
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert lab.merged_entries == 1


async def test_target_or_admission_changes_before_send_after_mark_quota_expires(
    lab: Lab,
) -> None:
    """The reading's reset equals the clock at the end of the last row load."""
    reset = int(lab.base) + 100
    lab.headers = on_pull(reset=str(reset))
    lab.hooks["final_load"] = setting_pinned(lab, float(reset))
    result = await lab.run()
    assert_withheld(lab, result, ("quota_unread",), UNDER_QUOTA)


async def test_target_or_admission_changes_before_send_after_mark_quota_and_expiry(
    lab: Lab,
) -> None:
    """The floor is judged before the grant's expiry at the final load."""
    lab.headers = on_pull(remaining="1")
    lab.hooks["final_load"] = setting_pinned(lab, grant_expiry(lab))
    result = await lab.run()
    assert_withheld(lab, result, ("quota",), UNDER_QUOTA)


async def test_target_or_admission_changes_before_send_after_mark_send_refused(
    lab: Lab,
) -> None:
    """The send's own floor refusal sent nothing: no read-back credits a merger."""
    lab.reads_merged = True
    lab.hooks["final_load"] = cache(lab, 1)
    result = await lab.run()
    assert_withheld(lab, result, ("quota",), UNDER_QUOTA)
    assert row(lab.store).merge_commit_sha is None


# --- after the merge transport was entered ------------------------------------


@pytest.mark.parametrize(
    ("reads_merged", "state"), [(True, "reconciled"), (False, "uncertain")]
)
async def test_target_or_admission_changes_before_send_after_mark_transport_error(
    lab: Lab, reads_merged: bool, state: str
) -> None:
    """The transport raises after the request entered it: today's handling stays."""
    lab.answer = "lost"
    lab.reads_merged = reads_merged
    await lab.run()
    assert lab.merged_entries == 1
    assert row(lab.store).state.value == state


# --- another execution, and a failed ending -----------------------------------


async def test_target_or_admission_changes_before_send_after_mark_winner_stays(
    lab: Lab,
) -> None:
    """Recovery takes the row during the reads and a fact refuses as well."""

    def taken() -> None:
        take_over(lab)
        lab.proof_head = None

    lab.hooks["pull"] = taken
    result = await lab.run()
    assert_nothing_entered(lab)
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert_winners_row(lab)


async def test_target_or_admission_changes_before_send_after_mark_ending_not_written(
    lab: Lab,
) -> None:
    """The unsent ending fails: nothing is sent and nothing settles it as unsent."""
    inner: Callable[[str, int, int, str], bool] = lab.store.compare_and_set

    def lose(key: str, expected: int, new: int, payload: str) -> bool:
        if '"unsent"' in payload:
            raise OSError("the write is lost")
        return inner(key, expected, new, payload)

    lab.store.compare_and_set = lose
    lab.hooks["mark"] = lambda: NO_PROOF(lab)
    result = await lab.run()
    assert_nothing_entered(lab)
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert result.reason.value in WITHHELD, result
    stored = row(lab.store)
    assert stored.state.value == "may_be_sent"
    asked = ("holds", stored.state.value, True, False)
    assert window_settlement("answered", *asked) == "wait"
    assert window_settlement("recovery", *asked) == "take_uncertain"


# --- cancellation at each read after the mark ---------------------------------

READS = ["pull", "branch", "facts", "landing_row", "pending"]


@pytest.mark.parametrize("point", READS)
async def test_target_or_admission_changes_before_send_after_mark_cancelled(
    lab: Lab, point: str
) -> None:
    await cancel_at(lab, point, None)
    assert_nothing_entered(lab)
    stored = row(lab.store)
    assert stored.state.value == "unsent", stored
    assert_named(stored.reason, ())


@pytest.mark.parametrize("point", READS)
async def test_target_or_admission_changes_before_send_after_mark_cancelled_taken(
    lab: Lab, point: str
) -> None:
    """Cancelled after recovery took the row: the winner's row is not touched."""
    await cancel_at(lab, point, lambda: take_over(lab))
    assert_nothing_entered(lab)
    assert_winners_row(lab)


async def test_target_or_admission_changes_before_send_after_mark_cancelled_in_send(
    lab: Lab,
) -> None:
    """Once the transport may have been entered, today's handling stays."""
    await cancel_at(lab, "merge", None)
    assert lab.merged_entries == 1
    assert row(lab.store).state.value == "may_be_sent"


# --- the first admission answers as before ------------------------------------


@pytest.mark.parametrize(
    ("over", "stored", "returned", "detail"),
    [
        ({"held": True}, "gate_refused", "window_refused", "gate_refused"),
        ({"proof_head": None}, "proof_missing", "window_refused", "proof_missing"),
        (
            {"pending": False},
            "admission_changed",
            "window_refused",
            "admission_changed",
        ),
        ({"tip": OTHER}, "mismatch_base_sha", "window_refused", "mismatch_base_sha"),
        ({"goal": "held"}, "goal_held", "gate_withheld", "goal_held"),
    ],
    ids=["hold", "no_proof", "not_pending", "tip", "goal"],
)
async def test_target_or_admission_changes_before_send_after_mark_first_admission(
    monkeypatch: pytest.MonkeyPatch,
    over: dict[str, Any],
    stored: str,
    returned: str,
    detail: str,
) -> None:
    world = Lab(monkeypatch, **over)
    result = await world.run()
    assert_nothing_entered(world)
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert (result.reason.value, result.detail) == (returned, detail)
    assert row(world.store).reason == stored


# --- the goal is the last read ------------------------------------------------
# ``final_load`` is the read of the window row. A hook set on the second read of
# the pending answer from there on lands on the one bound goal read after it.


def after_window_row(world: Lab, change: Callable[[Lab], None]) -> None:
    world.hooks["final_load"] = lambda: change(world)


def during_goal_read(world: Lab, change: Callable[[Lab], None]) -> None:
    def arm(armed: Lab) -> None:
        armed.hooks["after_last_pending"] = lambda: change(armed)

    after_window_row(world, arm)


@pytest.mark.parametrize(
    "change",
    [setting("goal", "held"), setting("goal_gone", True)],
    ids=["held", "gone"],
)
async def test_target_or_admission_changes_before_send_goal_withdrawn_after_window_row(
    lab: Lab, change: Callable[[Lab], None]
) -> None:
    after_window_row(lab, change)
    result = await lab.run()
    assert_withheld(lab, result, ("goal",))


async def test_target_or_admission_changes_before_send_goal_replaced_after_window_row(
    lab: Lab,
) -> None:
    """Admitted again, but not the judgment this command was made from."""
    after_window_row(lab, setting("goal_replaced", True))
    result = await lab.run()
    assert_withheld(lab, result, ("goal_replaced",))


async def test_target_or_admission_changes_before_send_window_ended_before_its_read(
    lab: Lab,
) -> None:
    lab.hooks["after_last_pending"] = lambda: setattr(lab, "setting", None)
    result = await lab.run()
    assert_withheld(lab, result, ("window", "grant"))


async def test_target_or_admission_changes_before_send_expiry_during_goal_read(
    lab: Lab,
) -> None:
    during_goal_read(lab, lambda world: setting_pinned(world, grant_expiry(world))())
    result = await lab.run()
    assert_withheld(lab, result, ("expired",))


async def test_target_or_admission_changes_before_send_goal_ages_during_goal_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The age is judged by the clock taken after the read."""
    world = Lab(monkeypatch)
    world.setting = world.grant_for(FAR)
    during_goal_read(world, old_judgment)
    result = await world.run()
    assert_withheld(world, result, ("goal",))


@pytest.mark.parametrize(
    ("interval", "change"),
    [
        # the grant taken back after the window row was read
        (after_window_row, setting("setting", None)),
        # the goal withdrawn after the goal was read
        (during_goal_read, setting("goal", "held")),
    ],
    ids=["grant_after_window_row", "goal_after_goal_read"],
)
async def test_target_or_admission_changes_before_send_open_intervals(
    lab: Lab,
    interval: Callable[[Lab, Callable[[Lab], None]], None],
    change: Callable[[Lab], None],
) -> None:
    """Measured, not closed: a change in either interval still sends the one request."""
    interval(lab, change)
    result = await lab.run()
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert lab.merged_entries == 1


async def test_target_or_admission_changes_before_send_one_goal_read_after_window_row(
    lab: Lab,
) -> None:
    """After the window row: one read of the workflow row, then the request."""
    seen: list[str] = []
    part = lab.writing_part()
    load = part._load_landing

    async def counted(key: str) -> Any:
        seen.append("row")
        return await load(key)

    def start(world: Lab) -> None:
        part._load_landing = counted
        world.loader = counted
        world.hooks["merge"] = lambda: seen.append("merge")

    after_window_row(lab, start)
    result = await lab.run()
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert seen == ["row", "merge"]


# --- the age limit and the goal read, at the last look ------------------------
# The first ``after_last_pending`` after the mark is the last read of the second
# admission: from there on, every config load and row read is the last look's.


def at_last_look(world: Lab, change: Callable[[], None]) -> None:
    world.hooks["after_last_pending"] = change


def goal_reads_after_window_row(world: Lab, seen: list[str]) -> None:
    async def counted(key: str) -> Any:
        seen.append("row")
        return await world.load_landing(key)

    world.hooks["final_load"] = lambda: setattr(world, "loader", counted)


def assert_goal_unreadable(world: Lab, result: Any, detail: str) -> None:
    assert_withheld(world, result, ("goal_unreadable",))
    named = f"goal_unreadable: {detail}"
    assert (result.reason.value, result.detail) == ("gate_withheld", named)
    assert row(world.store).reason == named


def without_limit(config: Any) -> Any:
    return dataclasses.replace(config, goal_fact_max_age=None)


def raising(error: type[Exception]) -> Callable[[], Any]:
    def load() -> Any:
        raise error("the contract cannot be read")

    return load


@pytest.mark.parametrize(
    "loader",
    [
        raising(OSError),
        raising(PrLandingContractConfigError),
        lambda: without_limit(load_contract_config()),
    ],
    ids=["file_unreadable", "contract_invalid", "no_limit"],
)
async def test_target_or_admission_changes_before_send_age_limit_unread(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, loader: Callable[[], Any]
) -> None:
    """No limit: a named refusal, no request, and the goal is not asked again."""
    seen: list[str] = []
    goal_reads_after_window_row(lab, seen)
    at_last_look(
        lab,
        lambda: monkeypatch.setattr(handler_module, "load_contract_config", loader),
    )
    result = await lab.run()
    assert_goal_unreadable(lab, result, "age_limit_unread")
    assert seen == []


@pytest.mark.parametrize(
    "error",
    [OSError, ValueError, RuntimeError],
    ids=["store", "undecodable", "other"],
)
async def test_target_or_admission_changes_before_send_last_goal_read_raises(
    lab: Lab, error: type[Exception]
) -> None:
    """The first read admitted; it never stands in for a last read that failed."""

    async def fail(key: str) -> Any:
        raise error("the row cannot be read")

    after_window_row(lab, setting("loader", fail))
    result = await lab.run()
    assert_goal_unreadable(lab, result, "read_failed")


async def test_target_or_admission_changes_before_send_nothing_after_goal_read(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit is taken first; after the goal read no file, load or await."""
    seen: list[str] = []

    def start() -> None:
        load_config = handler_module.load_contract_config
        opened = io.open

        async def counted(key: str) -> Any:
            stored = await lab.load_landing(key)
            seen.append("row")
            # Runs only if something yields to the loop before the request.
            asyncio.get_running_loop().call_soon(seen.append, "yield")
            return stored

        def limit() -> Any:
            seen.append("limit")
            return load_config()

        def file(*args: Any, **kwargs: Any) -> Any:
            seen.append("open")
            return opened(*args, **kwargs)

        lab.loader = counted
        monkeypatch.setattr(handler_module, "load_contract_config", limit)
        monkeypatch.setattr(io, "open", file)
        monkeypatch.setattr(builtins, "open", file)
        lab.hooks["merge"] = lambda: seen.append("merge")

    at_last_look(lab, start)
    result = await lab.run()
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    last_read = len(seen) - 1 - seen[::-1].index("row")
    assert "limit" in seen[:last_read], seen
    assert seen[last_read + 1 : seen.index("merge") + 1] == ["merge"], seen
