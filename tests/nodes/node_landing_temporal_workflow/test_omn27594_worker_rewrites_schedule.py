# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A landing worker that starts rewrites its installed schedule from the installed code (OMN-27594 AC8).

The schedule keeps the pass plan as its argument, so a merged change to the plan does not run until the schedule is
written again. The test server has no schedule service: the client here holds the schedule as the server would.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
import temporalio.worker
from temporalio.client import (
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleState,
    ScheduleUpdate,
)
from temporalio.service import RPCError, RPCStatusCode

from omnimarket.nodes.node_landing_temporal_workflow import runtime_landing_temporal

pytestmark = pytest.mark.unit

CFG = runtime_landing_temporal.contract_config()
SCHEDULE_ID = str(CFG["controller_tick"]["schedule_id"])
QUEUE = str(CFG["task_queue"])
CODE_PLAN = runtime_landing_temporal.build_controller_plan(CFG).model_dump_json()
OLD_PLAN = '{"written": "by older code"}'


class _Server:
    """The schedules a Temporal server holds; ``fail`` is the error every update answers."""

    def __init__(self, fail: RPCStatusCode | None = None) -> None:
        self.schedules: dict[str, Schedule] = {}
        self.created: list[str] = []
        self.fail = fail
        self.served = 0

    async def create_schedule(self, schedule_id: str, schedule: Schedule) -> None:
        self.created.append(schedule_id)
        self.schedules[schedule_id] = schedule

    def get_schedule_handle(self, schedule_id: str) -> Any:
        server = self

        async def update(updater: Callable[[Any], ScheduleUpdate]) -> None:
            if server.fail is not None:
                raise RPCError("update refused", server.fail, b"")
            held = server.schedules.get(schedule_id)
            if held is None:
                raise RPCError("schedule not found", RPCStatusCode.NOT_FOUND, b"")
            described = SimpleNamespace(description=SimpleNamespace(schedule=held))
            server.schedules[schedule_id] = updater(described).schedule

        return SimpleNamespace(update=update)


async def _installed(server: _Server, *, paused: bool) -> None:
    """The schedule as an earlier install left it: the plan of older code, the given state."""
    await runtime_landing_temporal.create_controller_schedule(
        server, CFG, task_queue=QUEUE
    )
    held = server.schedules[SCHEDULE_ID]
    server.schedules[SCHEDULE_ID] = replace(
        held,
        action=ScheduleActionStartWorkflow("older", OLD_PLAN, id="r", task_queue=QUEUE),
        state=ScheduleState(paused=paused, note="held by an operator"),
    )
    server.created.clear()


async def _start_worker(
    server: _Server, monkeypatch: pytest.MonkeyPatch, task_queue: str = QUEUE
) -> None:
    async def connect(target_host: str, namespace: str) -> _Server:
        return server

    class _Worker:
        def __init__(self, client: _Server, **kwargs: Any) -> None:
            self.client = client

        async def run(self) -> None:
            self.client.served += 1

    monkeypatch.setattr(runtime_landing_temporal, "_connect", connect)
    monkeypatch.setattr(temporalio.worker, "Worker", _Worker)
    await runtime_landing_temporal.run_worker("server:7233", "default", task_queue)


def _argument(server: _Server) -> object:
    action = server.schedules[SCHEDULE_ID].action
    assert isinstance(action, ScheduleActionStartWorkflow)
    return action.args[0]


@pytest.mark.parametrize("paused", [True, False])
async def test_worker_start_rewrites_the_plan_and_keeps_the_servers_state(
    monkeypatch: pytest.MonkeyPatch, paused: bool
) -> None:
    server = _Server()
    await _installed(server, paused=paused)
    await _start_worker(server, monkeypatch)
    assert _argument(server) == CODE_PLAN
    state = server.schedules[SCHEDULE_ID].state
    assert (state.paused, state.note) == (paused, "held by an operator")
    assert server.created == []
    assert server.served == 1


async def test_worker_start_creates_no_schedule_that_was_never_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    await _start_worker(server, monkeypatch)
    assert server.schedules == {}
    assert server.created == []
    assert server.served == 1


async def test_worker_on_another_task_queue_leaves_the_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    await _installed(server, paused=False)
    await _start_worker(server, monkeypatch, task_queue="a-side-queue")
    assert _argument(server) == OLD_PLAN
    assert server.served == 1


async def test_a_refused_rewrite_is_reported_and_the_worker_still_serves(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    server = _Server(fail=RPCStatusCode.UNAVAILABLE)
    await _installed(server, paused=False)
    await _start_worker(server, monkeypatch)
    assert _argument(server) == OLD_PLAN
    assert server.served == 1
    assert f"{SCHEDULE_ID} not rewritten" in capsys.readouterr().err
