# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A held pull request is read again when the reason for holding it ends (OMN-28437).

The orchestrator and the reread effect run as they are wired: the effect reads
the stored rows and publishes reconcile commands, the orchestrator answers them.
Time is a tick each second, as the runtime scheduler sends it. Modules this change
adds are imported inside the tests, so a test of behaviour that exists fails on the
behaviour and not on an import.
"""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.events.pr_landing.enum_pr_landing_state import EnumPrLandingState
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    HEAD_1,
    KEY,
    PR,
    REPO,
    T0,
    FixedClassifier,
    FixedGateFacts,
    GoalAdmittedHandler,
    admit_goal,
    answer,
    only_request,
    pr_fact,
    prompt,
    requests_in,
)

INTERVAL = timedelta(minutes=2)
SECOND = timedelta(seconds=1)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# The first interval that starts at least one whole interval after the first push.
FIRST = _EPOCH + ((T0 - _EPOCH) // INTERVAL + 2) * INTERVAL
RECONCILE_TOPIC = "onex.cmd.omnimarket.pr-landing-reconcile-requested.v1"
ROOT = Path(__file__).parents[2] / "src/omnimarket/nodes"


@pytest.fixture(autouse=True)
def _lane(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", "enforce")
    monkeypatch.setenv("ONEX_PR_LANDING_ARM_ACTION_MODE", "enforce")
    name = (
        "omnimarket.nodes.node_pr_landing_orchestrator.orchestration.reading_interval"
    )
    if importlib.util.find_spec(name):
        monkeypatch.setattr(f"{name}.load_reading_interval", lambda: INTERVAL)


class _Lander:
    def __init__(self, facts: FixedGateFacts) -> None:
        from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
            InMemoryPrLandingRowStore,
        )

        self.facts = facts
        self.store = InMemoryPrLandingRowStore()
        self.handler = GoalAdmittedHandler(
            gate_facts=facts, store=self.store, classifier=FixedClassifier()
        )
        self.clock = FIRST
        self.reads = 0

    async def _rows(self) -> list[dict[str, object]]:
        from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
            encode_row,
        )

        row, _ = await self.store.load(KEY)
        if row is None:
            return []
        in_flight = row.effect_in_flight is not None
        return [{"in_flight": in_flight, "payload_json": encode_row(row)}]

    def copy(self, interval: Callable[[], timedelta] = lambda: INTERVAL):
        """One running copy of the reread node."""
        from omnimarket.nodes.node_pr_landing_reread_effect.handlers.handler_pr_landing_reread import (
            HandlerPrLandingReread,
        )

        return HandlerPrLandingReread(
            rows=self._rows, reading_interval=interval, clock=lambda: self.clock
        )

    async def tick(self, node, at: datetime) -> list:
        from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

        self.clock = max(self.clock, at)
        return await node.handle(
            ModelRuntimeTick(
                now=at,
                tick_id=uuid4(),
                sequence_number=1,
                scheduled_at=at,
                correlation_id=uuid4(),
                scheduler_id="test",
                tick_interval_ms=1000,
            )
        )

    async def work_off(self, command) -> list:
        """The orchestrator takes one command and GitHub answers its reads."""
        emitted = await self.handler.handle(command)
        pending = requests_in(emitted)
        while pending:
            request = pending.pop(0)
            self.reads += request.operation.value == "read_pr_state"
            if request.operation.value == "read_pr_state":
                more = await self.handler.handle(answer(request, not_modified=True))
            elif request.operation.value == "read_head_checks":
                more = await self.handler.handle(answer(request))
            else:
                continue
            emitted += more
            pending += requests_in(more)
        return emitted

    async def run(
        self, nodes: list, start: int, intervals: int, *, slow: int = 0
    ) -> list:
        """A tick each second; each tick goes to one copy, as one consumer group does.

        The orchestrator takes a command ``slow`` seconds after it is published.
        """
        commands: list = []
        waiting: list[tuple[int, object]] = []
        ticks = int(intervals * INTERVAL / SECOND)
        for number in range(ticks):
            at = FIRST + start * INTERVAL + number * SECOND + SECOND / 5
            for command in await self.tick(nodes[number % len(nodes)], at):
                commands.append(command)
                waiting.append((number + slow, command))
            while waiting and waiting[0][0] <= number:
                await self.work_off(waiting.pop(0)[1])
        return commands

    async def state(self) -> EnumPrLandingState:
        row, _ = await self.store.load(KEY)
        assert row is not None
        assert row.landing is not None
        return row.landing.state

    async def observe(self, snapshot=None) -> list:
        """A first push, its PR read and, unless parked, its head checks."""
        read = only_request(await self.handler.handle(prompt()))
        emitted = await self.handler.handle(
            answer(read, pr_state=snapshot or pr_fact())
        )
        await admit_goal(self.handler, REPO, PR, HEAD_1)
        for request in requests_in(emitted):
            emitted += await self.handler.handle(answer(request))
        return emitted


def _hold() -> FixedGateFacts:
    from tests.unit.nodes.node_pr_landing_orchestrator.test_pr_landing_gate_facts_omn_20866 import (
        _hold as hold,
    )

    return FixedGateFacts(
        holds=(hold(f"omnimarket#{PR}", repo="omnimarket"),), pass_every_head=True
    )


@pytest.mark.parametrize("released", [True, False])
async def test_released_hold_is_read_again(released: bool) -> None:
    lander = _Lander(_hold())
    await lander.observe()
    assert await lander.state() is EnumPrLandingState.CHECKS_PENDING
    if released:
        lander.facts.holds = ()
    # Nothing but time passes: two intervals of ticks.
    commands = await lander.run([lander.copy()], 0, 2)
    assert commands
    if released:
        assert await lander.state() is EnumPrLandingState.READY
    else:
        assert await lander.state() is EnumPrLandingState.CHECKS_PENDING


async def test_one_reading_per_tick_ten_intervals_give_ten_commands() -> None:
    lander = _Lander(_hold())
    await lander.observe()
    # The orchestrator is busy: each command waits half a minute for it.
    commands = await lander.run([lander.copy()], 0, 10, slow=30)
    assert len(commands) == 10
    assert len({command.tick_id for command in commands}) == 10
    assert lander.reads == 10


async def test_one_reading_per_tick_two_copies_one_command_per_interval() -> None:
    lander = _Lander(_hold())
    await lander.observe()
    commands = await lander.run([lander.copy(), lander.copy()], 0, 3)
    assert len(commands) == 3


async def test_one_reading_per_tick_two_ticks_at_one_moment_ask_once() -> None:
    lander = _Lander(_hold())
    await lander.observe()
    at = FIRST + SECOND / 5
    (first,) = await lander.tick(lander.copy(), at)
    (second,) = await lander.tick(lander.copy(), at)
    assert first == second.model_copy(update={"tick_id": first.tick_id})
    assert first.tick_id == second.tick_id
    assert requests_in(await lander.handler.handle(first))
    assert await lander.handler.handle(second) == []


async def test_one_reading_per_tick_stopped_five_intervals_gives_one_command() -> None:
    """The stopped runtime starts again and is handed every tick it missed."""
    lander = _Lander(_hold())
    await lander.observe()
    node = lander.copy()
    lander.clock = FIRST + 5 * INTERVAL - SECOND
    commands = await lander.run([node], 0, 5)
    assert len(commands) == 1
    assert lander.reads == 1


async def test_one_reading_per_tick_a_backlog_of_commands_is_one_reading() -> None:
    """The orchestrator alone was stopped: five commands wait, one reading is asked."""
    lander = _Lander(_hold())
    await lander.observe()
    node = lander.copy()
    waiting = []
    for number in range(5):
        waiting += await lander.tick(node, FIRST + number * INTERVAL + SECOND / 5)
    assert len(waiting) == 5
    # The read is answered at the time it was asked, so later commands are newer;
    # the newest reading of the row is what drops them.
    for command in reversed(waiting):
        await lander.work_off(command)
    assert lander.reads == 1


async def test_one_reading_per_tick_a_new_group_over_old_ticks_asks_once_per_row() -> (
    None
):
    """A consumer group that never existed starts at the oldest tick kept."""
    lander = _Lander(_hold())
    await lander.observe()
    reads = []

    def interval() -> timedelta:
        reads.append(1)
        return INTERVAL

    node = lander.copy(interval)
    # The real time is on the edge of an interval, the worst case for the age rule.
    lander.clock = FIRST + 700 * INTERVAL
    old = 74_000
    commands: list = []
    for number in range(old + 1):
        commands += await lander.tick(node, lander.clock - (old - number) * SECOND)
    assert len(commands) == 1
    # One reading of the setting for the backlog, one for each tick still current.
    assert len(reads) <= int(INTERVAL / SECOND) + 1


@pytest.mark.parametrize("state", ["MERGED", "CLOSED"])
async def test_one_reading_per_tick_never_a_finished_row(state: str) -> None:
    lander = _Lander(_hold())
    await lander.observe()

    async def finished() -> list[dict[str, object]]:
        (row,) = await lander._rows()
        payload = json.loads(str(row["payload_json"]))
        payload["landing"]["state"] = state
        return [{"in_flight": False, "payload_json": json.dumps(payload)}]

    node = lander.copy()
    node._rows = finished
    assert await lander.run([node], 0, 3) == []


# Written before the rule: what is read in the interval that holds ``now``.
_WINDOW = FIRST


@pytest.mark.parametrize(
    ("changes", "due"),
    [
        ({"state": "MERGED"}, False),
        ({"state": "CLOSED"}, False),
        ({"state": "PARKED"}, True),
        ({"effect_in_flight": True}, False),
        ({"interval": None}, False),
        ({"interval": None, "last_read_at": None}, False),
        ({"last_read_at": None}, True),
        # Read in this interval already, long ago or just now.
        ({"last_read_at": _WINDOW + SECOND, "now": _WINDOW + INTERVAL - SECOND}, False),
        ({"last_read_at": _WINDOW, "now": _WINDOW}, False),
        # The next interval has begun, though less than one interval has passed.
        ({"last_read_at": _WINDOW - 10 * SECOND, "now": _WINDOW}, True),
        # A command older than the newest reading asks for nothing.
        ({"last_read_at": _WINDOW, "now": _WINDOW - INTERVAL}, False),
    ],
)
def test_one_reading_per_tick_due_cases(changes: dict[str, object], due: bool) -> None:
    from omnimarket.handlers.pr_landing_reading_due import reading_is_due
    from omnimarket.models.model_pr_landing_reading_due import (
        ModelPrLandingReadingDueRequest,
    )

    base: dict[str, object] = {
        "state": "CHECKS_PENDING",
        "effect_in_flight": False,
        "last_read_at": _WINDOW - INTERVAL,
        "now": _WINDOW,
        "interval": INTERVAL,
    }
    request = ModelPrLandingReadingDueRequest.model_validate(base | changes)
    assert reading_is_due(request) is due


def test_interval_is_a_setting_refused_by_name() -> None:
    from omnimarket.handlers.overlay_store.overlay_errors import (
        NodeOverlayNotFoundError,
    )
    from omnimarket.handlers.pr_landing_reading_setting import load_reading_interval

    with pytest.raises(NodeOverlayNotFoundError) as refused:
        load_reading_interval({})
    assert "pr_landing_reading.reading_interval_seconds" in str(refused.value)


@pytest.mark.parametrize(
    "node", ["node_pr_landing_orchestrator", "node_pr_landing_reread_effect"]
)
def test_interval_is_a_setting_named_without_a_value(node: str) -> None:
    contract = yaml.safe_load((ROOT / node / "contract.yaml").read_text())
    (setting,) = contract["settings"]
    assert setting == {
        "record": "pr_landing_reading",
        "key": "reading_interval_seconds",
        "type": "integer",
        "unit": "seconds",
        "meaning": setting["meaning"],
    }


async def test_interval_is_a_setting_unread_asks_nothing() -> None:
    from omnimarket.handlers.pr_landing_reading_setting import load_reading_interval

    lander = _Lander(_hold())
    await lander.observe()
    node = lander.copy(lambda: load_reading_interval({}))
    assert await lander.run([node], 0, 2) == []


def test_the_reconcile_topic_is_published_and_subscribed() -> None:
    effect = yaml.safe_load(
        (ROOT / "node_pr_landing_reread_effect/contract.yaml").read_text()
    )
    lander = yaml.safe_load(
        (ROOT / "node_pr_landing_orchestrator/contract.yaml").read_text()
    )
    assert effect["event_bus"]["publish_topics"] == [RECONCILE_TOPIC]
    assert RECONCILE_TOPIC in lander["event_bus"]["subscribe_topics"]


@pytest.mark.parametrize(
    ("snapshot", "code"),
    [
        ({"draft": True}, "draft"),
        ({"labels": ("do-not-merge",)}, "held_by_label"),
        ({"title": "a change with no ticket"}, "no_ticket"),
        ({"base_ref": "release"}, "base_not_served"),
    ],
)
async def test_parked_names_its_reason(snapshot: dict, code: str) -> None:
    lander = _Lander(_hold())
    base = snapshot.pop("base_ref", None)
    fact = pr_fact(**snapshot)
    if base:
        fact = fact.model_copy(update={"base_ref": base})
    emitted = await lander.observe(fact)
    parked = [e for e in emitted if getattr(e, "to_state", None) == "PARKED"]
    assert await lander.state() is EnumPrLandingState.PARKED
    assert parked
    assert all(e.withheld_reason.startswith(f"{code}: ") for e in parked)
