# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Nothing is waited for between the last goal read and the merge (OMN-28782).

The real handler runs with its production landing-row reader. Only the database
pool under that reader and the source host are stand-ins: the pool records what
is opened and closed, and the source host records each request and whether the
goal was already withdrawn when the request reached it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest
from omnibase_infra.runtime.providers.provider_postgres_pool import ProviderPostgresPool

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    handler_pr_landing_github as handler_module,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    pending_command,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.handler_pr_landing_github import (
    HandlerPrLandingGithubEffect,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    decode_row,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    passing_gate_facts,
)
from tests.unit.nodes.node_pr_landing_orchestrator.test_pr_landing_window_dispatch_omn_28609 import (
    KEY,
    ROW_KEY,
    World,
    granted_command,
    to_the_arm,
    writes_of,
)

pytestmark = pytest.mark.asyncio

_DSN = "postgresql://reader:reader@localhost:5432/omnibase_infra"


@pytest.fixture
def _ordinary_merge_lane() -> None:
    """These run the contract as shipped, ``windowed``."""


class _Acquire:
    """``pool.acquire()``: awaitable and an async context manager, as asyncpg's."""

    def __init__(self, pool: _Pool) -> None:
        self._pool = pool
        self._connection: _Connection | None = None

    def __await__(self) -> Any:
        return self._take().__await__()

    async def _take(self) -> _Connection:
        await asyncio.sleep(0)
        if self._pool.lab.acquire_fails:
            raise OSError("no connection to give")
        self._pool.held += 1
        return _Connection(self._pool)

    async def __aenter__(self) -> _Connection:
        self._connection = await self._take()
        return self._connection

    async def __aexit__(self, *_: object) -> None:
        assert self._connection is not None
        await self._pool.release(self._connection)


class _Connection:
    def __init__(self, pool: _Pool) -> None:
        self._pool = pool

    async def fetchrow(self, _query: str, key: str) -> dict[str, object] | None:
        return await self._pool.lab.fetch(self._pool, key)


class _Pool:
    def __init__(self, lab: Lab) -> None:
        self.lab = lab
        self.held = 0
        self.closed = False
        #: This pool answered the read after the window row: the goal's last one.
        self.answered_goal = False

    def acquire(self) -> _Acquire:
        return _Acquire(self)

    async def release(self, _connection: _Connection) -> None:
        await asyncio.sleep(0)
        self.held -= 1
        if self.lab.release_error is not None and self.answered_goal:
            raise self.lab.release_error

    async def close(self) -> None:
        await self.lab.closing(self)
        self.closed = True
        if self.lab.close_error is not None and self.answered_goal:
            raise self.lab.close_error


class Lab(World):
    """The dispatch world with the production row reader over a stand-in pool."""

    def __init__(self) -> None:
        super().__init__()
        self.pools: list[_Pool] = []
        self.events: list[str] = []
        self.marked = False
        self.window_row_read = False
        self.withdrawn = False
        #: Requests that reached the source host after the goal was withdrawn.
        self.late: list[ModelGithubHttpRequest] = []
        self.create_fails_after_mark = False
        self.acquire_fails_after_mark = False
        self.create_hangs_after_mark: Callable[[], Awaitable[None]] | None = None
        self.acquire_fails = False
        self.fetch_error: Exception | None = None
        self.close_error: Exception | None = None
        self.release_error: Exception | None = None
        self.on_close: Callable[[_Pool], Awaitable[None]] | None = None
        self.on_goal_read: Callable[[], Awaitable[None]] | None = None
        self.on_merge: Callable[[], Awaitable[None]] | None = None
        store_load = self.store.load
        guarded = self.store.compare_and_set_guarded

        def load(key: str) -> Any:
            if self.marked and key == ROW_KEY:
                self.window_row_read = True
                self.events.append("window_row")
            return store_load(key)

        def mark(*args: Any, **kwargs: Any) -> bool:
            landed = guarded(*args, **kwargs)
            self.marked = self.marked or landed
            return landed

        self.store.load = load  # the store is this test's own stand-in
        self.store.compare_and_set_guarded = mark

    # --- the database ---

    async def create(self) -> _Pool:
        await asyncio.sleep(0)
        if self.marked:
            if self.create_hangs_after_mark is not None:
                await self.create_hangs_after_mark()
            if self.create_fails_after_mark:
                raise OSError("the database does not answer")
            self.acquire_fails = self.acquire_fails_after_mark
        pool = _Pool(self)
        self.pools.append(pool)
        return pool

    async def fetch(self, pool: _Pool, key: str) -> dict[str, object] | None:
        await asyncio.sleep(0)
        goal = self.marked and self.window_row_read
        if goal:
            pool.answered_goal = True
            self.window_row_read = False
            if self.on_goal_read is not None:
                await self.on_goal_read()
            if self.fetch_error is not None:
                raise self.fetch_error
        stored = self.state.get(key)
        if goal:
            self.events.append("goal_read")
            # Runs only if something yields to the loop before the request.
            asyncio.get_running_loop().call_soon(self.events.append, "yield")
        if stored is None:
            return None
        return {"payload_json": stored[0], "version": stored[1]}

    async def closing(self, pool: _Pool) -> None:
        self.events.append("close_goal" if pool.answered_goal else "close")
        if self.on_close is not None:
            await self.on_close(pool)
        await asyncio.sleep(0)

    def withdraw(self) -> None:
        payload, version = self.state[KEY]
        row = decode_row(payload).model_copy(update={"goal": None})
        self.state[KEY] = (row.model_dump_json(), version + 1)
        self.withdrawn = True

    # --- the source host ---

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        if "mergePullRequest(" in json.dumps(request.body):
            self.events.append("request")
            if self.withdrawn:
                self.late.append(request)
            if self.on_merge is not None:
                await self.on_merge()
        return await super().send(request)

    # --- the handler ---

    def writing_part(self, **extra: Any) -> HandlerPrLandingGithubEffect:
        return HandlerPrLandingGithubEffect(
            self,
            gate_facts_factory=lambda _config: passing_gate_facts(),
            window_setting=self.read_setting,
            window_store=lambda _setting: self.store,
            **extra,
        )

    def goal_pool_is_open(self) -> bool:
        return [p.closed for p in self.pools if p.answered_goal] == [False]

    def assert_all_closed(self) -> None:
        assert self.pools, "no connection pool was opened"
        assert [p for p in self.pools if not p.closed] == []
        assert [p for p in self.pools if p.held] == []


@pytest.fixture
def lab(monkeypatch: pytest.MonkeyPatch) -> Lab:
    world = Lab()
    settings = SimpleNamespace(
        omnibase_infra_db_url=SimpleNamespace(get_secret_value=lambda: _DSN)
    )
    # The reader's module has this name before and after the repair.
    for module in (handler_module, pending_command):
        monkeypatch.setattr(module, "get_settings", lambda: settings, raising=False)

    async def create(_provider: ProviderPostgresPool) -> _Pool:
        return await world.create()

    monkeypatch.setattr(ProviderPostgresPool, "create", create)
    return world


def _sync(action: Callable[[], None]) -> Callable[[], Awaitable[None]]:
    async def run() -> None:
        action()

    return run


def only_merge(lab: Lab, result: object) -> None:
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert len(lab.merges) == 1
    assert lab.window_row().state.value == "reconciled"


def refused(lab: Lab, result: object, detail_prefix: str) -> None:
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert result.detail.startswith(detail_prefix), result
    assert lab.merges == []


def hold_close(lab: Lab, *, goal_pool: bool) -> None:
    """A slow close of one reader, with the goal withdrawn while it waits."""

    async def slow(pool: _Pool) -> None:
        if lab.marked and pool.answered_goal is goal_pool and not lab.withdrawn:
            await asyncio.sleep(0.05)
            lab.withdraw()

    lab.on_close = slow


# --- AC1: the goal read is directly before the request ------------------------


async def test_goal_read_is_directly_before_the_request_slow_close_of_its_reader(
    lab: Lab,
) -> None:
    """The reader that answered the goal closes slowly; the goal goes in the wait."""
    command = await granted_command(lab)
    hold_close(lab, goal_pool=True)
    result = await lab.writing_part().handle(command)
    assert lab.withdrawn, "the slow close never happened"
    assert lab.late == [], "a request reached the source host after the withdrawal"
    only_merge(lab, result)
    assert lab.events.index("request") < lab.events.index("close_goal"), lab.events


async def test_goal_read_is_directly_before_the_request_withdrawn_in_an_earlier_close(
    lab: Lab,
) -> None:
    """A slow close before the last read: the last read sees it, nothing is sent."""
    command = await granted_command(lab)
    hold_close(lab, goal_pool=False)
    result = await lab.writing_part().handle(command)
    assert lab.withdrawn
    refused(lab, result, "goal_")
    lab.assert_all_closed()


async def test_goal_read_is_directly_before_the_request_nothing_is_awaited(
    lab: Lab,
) -> None:
    """No turn of the event loop lies between the goal's answer and the send."""
    command = await granted_command(lab)
    result = await lab.writing_part().handle(command)
    only_merge(lab, result)
    after = lab.events[lab.events.index("goal_read") :]
    assert after[:2] == ["goal_read", "request"], lab.events


async def test_goal_read_is_directly_before_the_request_after_the_window_row(
    lab: Lab,
) -> None:
    """The order is the window row, then the goal, then the request."""
    command = await granted_command(lab)
    result = await lab.writing_part().handle(command)
    only_merge(lab, result)
    events = lab.events
    assert (
        events.index("window_row") < events.index("goal_read") < events.index("request")
    ), events


@pytest.mark.parametrize("part", ["close", "release"])
async def test_goal_read_is_directly_before_the_request_failing_close_keeps_result(
    lab: Lab, caplog: pytest.LogCaptureFixture, part: str
) -> None:
    """A close that fails is logged by its class and changes no result."""
    command = await granted_command(lab)
    error = ConnectionResetError("private-diagnostic")
    if part == "close":
        lab.close_error = error
    else:
        lab.release_error = error
    caplog.set_level(logging.WARNING)
    result = await lab.writing_part().handle(command)
    only_merge(lab, result)
    lab.assert_all_closed()
    assert "ConnectionResetError" in caplog.text
    assert "private-diagnostic" not in caplog.text


async def test_goal_read_is_directly_before_the_request_failing_close_keeps_refusal(
    lab: Lab,
) -> None:
    command = await granted_command(lab)
    lab.on_goal_read = _sync(lab.withdraw)
    lab.close_error = ConnectionResetError("x")
    result = await lab.writing_part().handle(command)
    refused(lab, result, "goal_")


# --- AC2: the landing row reader closes on every road --------------------------


async def test_landing_row_reader_closes_after_a_sent_request(lab: Lab) -> None:
    command = await granted_command(lab)
    result = await lab.writing_part().handle(command)
    only_merge(lab, result)
    lab.assert_all_closed()


async def test_landing_row_reader_closes_only_once_the_request_is_answered(
    lab: Lab,
) -> None:
    """The last reader is open while the request is out, and closed afterwards."""
    command = await granted_command(lab)
    open_at_send: list[bool] = []
    lab.on_merge = _sync(lambda: open_at_send.append(lab.goal_pool_is_open()))
    result = await lab.writing_part().handle(command)
    only_merge(lab, result)
    assert open_at_send == [True], lab.events
    lab.assert_all_closed()


async def test_landing_row_reader_closes_after_a_goal_refusal(lab: Lab) -> None:
    command = await granted_command(lab)
    lab.on_goal_read = _sync(lab.withdraw)
    result = await lab.writing_part().handle(command)
    refused(lab, result, "goal_")
    lab.assert_all_closed()


async def test_landing_row_reader_closes_after_a_window_refusal(lab: Lab) -> None:
    """The window row check refuses in the last look, so the goal is not read."""
    command = await granted_command(lab)

    async def replace_grant(_pool: _Pool) -> None:
        if lab.marked:
            lab.open_window(issuer="another")

    lab.on_close = replace_grant
    result = await lab.writing_part().handle(command)
    refused(lab, result, "")
    assert "goal_read" not in lab.events
    lab.assert_all_closed()


async def test_landing_row_reader_closes_after_a_refusal_before_the_mark(
    lab: Lab,
) -> None:
    command = await granted_command(lab)
    lab.withdraw()
    result = await lab.writing_part().handle(command)
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert lab.merges == []
    lab.assert_all_closed()


async def test_landing_row_reader_closes_after_an_exception_in_the_judgment(
    lab: Lab,
) -> None:
    command = await granted_command(lab)

    def broken(_request: object) -> Any:
        raise RuntimeError("the judgment is broken")

    with pytest.raises(RuntimeError, match="judgment is broken"):
        await lab.writing_part(last_look=broken).handle(command)
    assert lab.merges == []
    lab.assert_all_closed()


async def test_landing_row_reader_closes_after_a_failed_goal_read(lab: Lab) -> None:
    command = await granted_command(lab)
    lab.fetch_error = OSError("lost")
    result = await lab.writing_part().handle(command)
    refused(lab, result, "goal_unreadable: read_failed")
    lab.assert_all_closed()


async def _cancel_while(lab: Lab, attribute: str) -> None:
    """Run until the named step hangs, then cancel the run."""
    command = await granted_command(lab)
    reached = asyncio.Event()

    async def hang() -> None:
        reached.set()
        await asyncio.Event().wait()

    setattr(lab, attribute, hang)
    task = asyncio.create_task(lab.writing_part().handle(command))
    await asyncio.wait_for(reached.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_landing_row_reader_closes_when_cancelled_in_the_goal_read(
    lab: Lab,
) -> None:
    await _cancel_while(lab, "on_goal_read")
    assert lab.merges == []
    assert lab.window_row().reason == "admission_cancelled"
    lab.assert_all_closed()


async def test_landing_row_reader_closes_when_cancelled_waiting_for_an_answer(
    lab: Lab,
) -> None:
    """The request left and its answer never comes: the row stays may-be-sent."""
    await _cancel_while(lab, "on_merge")
    assert lab.events.count("request") == 1
    assert lab.window_row().state.value == "may_be_sent"
    lab.assert_all_closed()


async def test_landing_row_reader_closes_when_cancelled_while_opening(
    lab: Lab,
) -> None:
    await _cancel_while(lab, "create_hangs_after_mark")
    assert lab.merges == []
    assert lab.window_row().reason == "admission_cancelled"
    lab.assert_all_closed()


async def test_landing_row_reader_closes_after_an_answer_that_was_lost(
    lab: Lab,
) -> None:
    command = await granted_command(lab)
    lab.answer = "lost"
    result = await lab.writing_part().handle(command)
    assert isinstance(result, ModelPrLandingGithubFailed), result
    lab.assert_all_closed()


@pytest.mark.parametrize(
    "fault", ["create_fails_after_mark", "acquire_fails_after_mark"]
)
async def test_landing_row_reader_closes_when_it_cannot_be_opened(
    lab: Lab, fault: str
) -> None:
    command = await granted_command(lab)
    setattr(lab, fault, True)
    result = await lab.writing_part().handle(command)
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert lab.merges == []
    assert lab.window_row().state.value != "may_be_sent"
    lab.assert_all_closed()


async def test_landing_row_reader_closes_for_a_command_delivered_twice(
    lab: Lab,
) -> None:
    command = await granted_command(lab)
    part = lab.writing_part()
    first, second = await asyncio.gather(part.handle(command), part.handle(command))
    assert sorted(type(r).__name__ for r in (first, second)) == [
        "ModelPrLandingGithubCompleted",
        "ModelPrLandingGithubFailed",
    ], (first, second)
    assert len(lab.merges) == 1
    lab.assert_all_closed()


@pytest.mark.parametrize("goal", ["kept", "withdrawn"])
async def test_landing_row_reader_closes_on_the_road_without_a_window(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, goal: str
) -> None:
    """The ordinary arm keeps ``load_landing_row``: each pool it opens closes."""
    monkeypatch.setattr(handler_module, "read_merge_lane", lambda: "ordinary")
    lab.setting = None
    (command,) = writes_of(await to_the_arm(lab))
    assert command.window_number is None
    if goal == "withdrawn":
        lab.withdraw()
    result = await lab.writing_part().handle(command)
    expected = (
        ModelPrLandingGithubCompleted if goal == "kept" else ModelPrLandingGithubFailed
    )
    assert isinstance(result, expected), result
    lab.assert_all_closed()
