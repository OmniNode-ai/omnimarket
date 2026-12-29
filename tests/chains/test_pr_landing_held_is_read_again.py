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

import importlib
import importlib.util
import json
import sqlite3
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
    reconcile,
    requests_in,
)
from tests.unit.nodes.node_pr_landing_orchestrator.test_pr_landing_gate_facts_omn_20866 import (
    _hold,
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
        # What GitHub answers a PR read with; None is "not modified".
        self.snapshot = None
        self.emitted: list = []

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
                reply = (
                    answer(request, not_modified=True)
                    if self.snapshot is None
                    else answer(request, pr_state=self.snapshot)
                )
                more = await self.handler.handle(reply)
            elif request.operation.value == "read_head_checks":
                # The head has not changed: a read that sends the last etag is
                # answered "not modified".
                more = await self.handler.handle(
                    answer(
                        request,
                        not_modified=request.etag is not None,
                        etag=request.etag,
                    )
                )
            else:
                continue
            emitted += more
            pending += requests_in(more)
        self.emitted += emitted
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
        self.emitted += emitted
        return emitted

    async def row(self):
        row, _ = await self.store.load(KEY)
        assert row is not None
        return row

    def reasons(self) -> list[str]:
        """The reason on every transition that left the pull request waiting."""
        return [
            str(event.withheld_reason)
            for event in self.emitted
            if getattr(event, "to_state", None) == "CHECKS_PENDING"
            and getattr(event, "trigger", None) != "pr_opened"
            and event.withheld_reason is not None
        ]


def _unproven() -> FixedGateFacts:
    """A reason that keeps a pull request waiting: no lab proof for its head."""
    return FixedGateFacts()


class _StoredSeconds:
    """A settings store that holds one stored interval."""

    def __init__(self, seconds: int) -> None:
        self.document = {"reading_interval_seconds": seconds}

    async def write_version(self, record: object) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        assert overlay_id == "pr_landing_reading"
        return {"document": self.document}


def _stored_row(payload: dict, number: int, state: str) -> tuple[str, str, bool, str]:
    """One row as the state seam writes it: the state columns beside the payload."""
    key = f"{REPO}#{number}"
    payload = payload | {"pr_number": number, "landing_key": key, "state": state}
    payload["landing"] = payload["landing"] | {"state": state}
    return key, state, bool(payload["in_flight"]), json.dumps(payload)


async def test_released_hold_is_read_again_from_the_stored_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No injected row reader: the node's own query runs against a stored table."""
    import asyncpg

    from omnimarket.nodes.node_pr_landing_reread_effect.handlers.handler_pr_landing_reread import (
        HandlerPrLandingReread,
    )

    waiting = _Lander(_unproven())
    await waiting.observe()
    parked = _Lander(_unproven())
    await parked.observe(pr_fact(draft=True))
    ((waiting_row,), (parked_row,)) = (await waiting._rows(), await parked._rows())
    held = json.loads(str(waiting_row["payload_json"]))
    drafted = json.loads(str(parked_row["payload_json"]))

    table = sqlite3.connect(":memory:")
    table.row_factory = sqlite3.Row
    table.execute(
        "CREATE TABLE pr_landing_workflow_state "
        "(landing_key TEXT PRIMARY KEY, state TEXT, in_flight BOOLEAN, payload TEXT)"
    )
    table.executemany(
        "INSERT INTO pr_landing_workflow_state VALUES (?, ?, ?, ?)",
        [
            _stored_row(held, 1, "CHECKS_PENDING"),
            _stored_row(drafted, 2, "PARKED"),
            _stored_row(held, 3, "MERGED"),
            _stored_row(held, 4, "CLOSED"),
        ],
    )

    class _Connection:
        async def fetch(self, sql: str) -> list[sqlite3.Row]:
            # The one cast the table of this test has no word for.
            return table.execute(sql.replace("payload::text", "payload")).fetchall()

        async def close(self) -> None:
            return None

    async def connect(dsn: str) -> _Connection:
        return _Connection()

    monkeypatch.setattr(asyncpg, "connect", connect)
    monkeypatch.setenv("OMNIBASE_INFRA_DB_URL", "postgresql://stored-rows.invalid/db")
    node = HandlerPrLandingReread(
        reading_interval=lambda: INTERVAL, clock=lambda: FIRST
    )
    commands = await waiting.tick(node, FIRST + SECOND / 5)
    assert [command.pr_number for command in commands] == [1, 2]


def _imported(declared: dict[str, str], key: str = "name") -> type:
    return getattr(importlib.import_module(declared["module"]), declared[key])


async def test_released_hold_is_read_again_over_the_declared_route() -> None:
    """A tick and its command travel as the two contracts declare them."""
    effect = yaml.safe_load(
        (ROOT / "node_pr_landing_reread_effect/contract.yaml").read_text()
    )
    orchestrator = yaml.safe_load(
        (ROOT / "node_pr_landing_orchestrator/contract.yaml").read_text()
    )
    tick_topic = "onex.intent.platform.runtime-tick.v1"
    assert effect["event_bus"]["subscribe_topics"] == [tick_topic]
    assert [sub["topic"] for sub in effect["input_subscriptions"]] == [tick_topic]
    (tick_route,) = effect["handler_routing"]["handlers"]
    model = effect["input_model"]
    declared = f"{model['module']}.{model['name']}"
    assert tick_route["event_model"] == declared
    assert effect["handler"]["input_model"] == declared
    (published,) = effect["published_events"]
    assert effect["event_bus"]["publish_topics"] == [published["topic"]]
    assert published["event_type"] == effect["output_model"]["name"].removeprefix(
        "Model"
    )
    (route,) = [
        entry
        for entry in orchestrator["handler_routing"]["handlers"]
        if entry["topic"] == published["topic"]
    ]
    assert route["operation"] == "pr_landing.orchestrate.reconcile"
    assert published["topic"] in orchestrator["event_bus"]["subscribe_topics"]
    command_model = _imported(route["event_model"])
    assert command_model is _imported(effect["output_model"])

    lander = _Lander(_unproven())
    await lander.observe()
    assert isinstance(lander.handler, _imported(route["handler"]))
    node = _imported(effect["handler"], "class")(
        rows=lander._rows,
        reading_interval=lambda: INTERVAL,
        clock=lambda: FIRST,
    )
    (command,) = await lander.tick(node, FIRST + SECOND / 5)
    delivered = command_model.model_validate_json(command.model_dump_json())
    emitted = await lander.handler.handle(delivered)
    assert only_request(emitted).operation.value == "read_pr_state"


async def test_released_hold_is_read_again_for_a_parked_row() -> None:
    lander = _Lander(FixedGateFacts(pass_every_head=True))
    await lander.observe(pr_fact(draft=True))
    assert await lander.state() is EnumPrLandingState.PARKED
    # The draft mark is taken off and no event says so.
    lander.snapshot = pr_fact()
    await lander.run([lander.copy()], 0, 2)
    assert await lander.state() is EnumPrLandingState.READY


@pytest.mark.parametrize("released", [True, False])
async def test_released_hold_is_read_again(released: bool) -> None:
    lander = _Lander(_unproven())
    await lander.observe()
    assert await lander.state() is EnumPrLandingState.CHECKS_PENDING
    # The waiting head keeps no etag, so the next read is a full one.
    assert (await lander.row()).head_checks_etag is None
    (reason,) = lander.reasons()
    assert reason.startswith("lab_pass_missing: ")
    if released:
        lander.facts.pass_every_head = True
    # Nothing but time passes: two intervals of ticks.
    commands = await lander.run([lander.copy()], 0, 2)
    assert commands
    if released:
        assert await lander.state() is EnumPrLandingState.READY
    else:
        assert await lander.state() is EnumPrLandingState.CHECKS_PENDING
        assert (await lander.row()).head_checks_etag is None
        # Each reading names it again.
        assert len(lander.reasons()) > 1
        assert set(lander.reasons()) == {reason}


async def test_hold_row_needs_no_release() -> None:
    """A HOLD row stops nothing: a reading alone takes the waiting head to ready."""
    lander = _Lander(FixedGateFacts(holds=(_hold(f"omnimarket#{PR}"),)))
    await lander.observe()
    assert await lander.state() is EnumPrLandingState.CHECKS_PENDING
    (reason,) = lander.reasons()
    assert reason.startswith("lab_pass_missing: ")
    lander.facts.pass_every_head = True
    await lander.run([lander.copy()], 0, 2)
    assert await lander.state() is EnumPrLandingState.READY
    (ready,) = [
        event for event in lander.emitted if getattr(event, "to_state", None) == "READY"
    ]
    assert ready.holds_without_force == ("hold_row:2026-10-10T16:00:00Z-some-lane",)


async def test_one_reading_per_tick_ten_intervals_give_ten_commands() -> None:
    lander = _Lander(_unproven())
    await lander.observe()
    # The orchestrator is busy: each command waits half a minute for it.
    commands = await lander.run([lander.copy()], 0, 10, slow=30)
    assert len(commands) == 10
    assert len({command.tick_id for command in commands}) == 10
    assert lander.reads == 10


async def test_one_reading_per_tick_two_copies_one_command_per_interval() -> None:
    lander = _Lander(_unproven())
    await lander.observe()
    commands = await lander.run([lander.copy(), lander.copy()], 0, 3)
    assert len(commands) == 3


async def test_one_reading_per_tick_two_ticks_at_one_moment_ask_once() -> None:
    lander = _Lander(_unproven())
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
    lander = _Lander(_unproven())
    await lander.observe()
    node = lander.copy()
    lander.clock = FIRST + 5 * INTERVAL - SECOND
    commands = await lander.run([node], 0, 5)
    assert len(commands) == 1
    assert lander.reads == 1


async def test_one_reading_per_tick_a_backlog_of_commands_is_one_reading() -> None:
    """The orchestrator alone was stopped: five commands wait, one reading is asked."""
    lander = _Lander(_unproven())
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
    lander = _Lander(_unproven())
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
    lander = _Lander(_unproven())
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

    lander = _Lander(_unproven())
    await lander.observe()
    node = lander.copy(lambda: load_reading_interval({}))
    assert await lander.run([node], 0, 2) == []


async def test_interval_is_a_setting_missing_refuses_the_reconcile_by_name(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from omnimarket.handlers.pr_landing_reading_setting import load_reading_interval
    from omnimarket.handlers.scheduled_overlay_refusal import (
        ScheduledOverlayRefusalLatch,
    )
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration import (
        reading_interval,
    )

    stored, unset = _Lander(_unproven()), _Lander(_unproven())
    await stored.observe()
    await unset.observe()
    # With the setting, this command asks for a reading.
    asked = await stored.handler.handle(reconcile(FIRST + 5 * INTERVAL))
    assert only_request(asked).operation.value == "read_pr_state"

    monkeypatch.setattr(
        reading_interval, "load_reading_interval", lambda: load_reading_interval({})
    )
    monkeypatch.setattr(
        reading_interval,
        "_REFUSALS",
        ScheduledOverlayRefusalLatch("node_pr_landing_orchestrator"),
    )
    emitted = await unset.handler.handle(reconcile(FIRST + 5 * INTERVAL))
    assert requests_in(emitted) == []
    assert "pr_landing_reading.reading_interval_seconds" in caplog.text


STORED = timedelta(seconds=300)


def _store_holds_300(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real loader, over a store whose number is not the two minutes of old."""
    from omnimarket.handlers import pr_landing_reading_setting
    from omnimarket.handlers.overlay_store import customer_path_settings
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration import (
        reading_interval,
    )

    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda *_args, **_kwargs: _StoredSeconds(300),
    )
    # Takes off the fixed interval the autouse fixture puts on the orchestrator.
    monkeypatch.setattr(
        reading_interval,
        "load_reading_interval",
        pr_landing_reading_setting.load_reading_interval,
    )


def test_interval_is_a_setting_the_stored_number_is_loaded() -> None:
    from omnimarket.handlers.pr_landing_reading_setting import load_reading_interval

    assert load_reading_interval({}, store=_StoredSeconds(300)) == STORED


async def test_interval_is_a_setting_the_stored_number_spaces_the_ticks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_pr_landing_reread_effect.handlers.handler_pr_landing_reread import (
        HandlerPrLandingReread,
    )

    _store_holds_300(monkeypatch)
    lander = _Lander(_unproven())
    await lander.observe()
    # No injected interval: the node reads the store itself.
    node = HandlerPrLandingReread(rows=lander._rows, clock=lambda: lander.clock)
    start = _EPOCH + ((FIRST - _EPOCH) // STORED + 1) * STORED
    asked = []
    for number in range(int(3 * STORED / SECOND)):
        asked += await lander.tick(node, start + number * SECOND + SECOND / 5)
    assert [command.requested_at for command in asked] == [
        start,
        start + STORED,
        start + 2 * STORED,
    ]


async def test_interval_is_a_setting_the_stored_number_spaces_the_readings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _store_holds_300(monkeypatch)
    lander = _Lander(_unproven())
    await lander.observe()
    # A moment both two and five minute slots start on.
    both = timedelta(minutes=10)
    start = _EPOCH + ((FIRST - _EPOCH) // both + 1) * both
    await lander.work_off(reconcile(start))
    assert lander.reads == 1
    # Three minutes on: a new two-minute slot, the same five-minute one.
    await lander.work_off(reconcile(start + timedelta(minutes=3), "tick-2"))
    assert lander.reads == 1
    await lander.work_off(reconcile(start + STORED, "tick-3"))
    assert lander.reads == 2


def test_interval_is_a_setting_no_config_holds_a_value() -> None:
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
        load_contract_config,
    )
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.core import (
        PrLandingOrchestratorConfig,
    )

    assert PrLandingOrchestratorConfig().head_checks_poll_interval is None
    assert load_contract_config().head_checks_poll_interval is None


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
        ({"title": "a change with no ticket"}, "no_ticket"),
        ({"base_ref": "release"}, "base_not_served"),
    ],
)
async def test_parked_names_its_reason(snapshot: dict, code: str) -> None:
    lander = _Lander(_unproven())
    base = snapshot.pop("base_ref", None)
    fact = pr_fact(**snapshot)
    if base:
        fact = fact.model_copy(update={"base_ref": base})
    emitted = await lander.observe(fact)
    parked = [e for e in emitted if getattr(e, "to_state", None) == "PARKED"]
    assert await lander.state() is EnumPrLandingState.PARKED
    assert parked
    assert all(e.withheld_reason.startswith(f"{code}: ") for e in parked)


async def test_parked_names_its_reason_after_it_was_ready() -> None:
    lander = _Lander(FixedGateFacts(pass_every_head=True))
    await lander.observe()
    assert await lander.state() is EnumPrLandingState.READY
    read = only_request(await lander.handler.handle(prompt(FIRST + INTERVAL)))
    emitted = await lander.handler.handle(answer(read, pr_state=pr_fact(draft=True)))
    parked = [e for e in emitted if getattr(e, "to_state", None) == "PARKED"]
    assert await lander.state() is EnumPrLandingState.PARKED
    assert parked
    assert all(e.withheld_reason.startswith("draft: ") for e in parked)
