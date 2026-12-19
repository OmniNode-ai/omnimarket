# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger handler runs on one thread, so the serve's memory stops growing per handled command (OMN-27896).

Every command the serve appends reads the database's trailing window of rows into one large string. Run on the
event loop's default executor (32 workers), that read lands on a different worker each time and every worker
allocates from its own glibc arena, which keeps what it freed: the lab dev serve grew 35 to 50 MB a minute
with Python's live bytes flat (32 arenas holding 32 to 41 MB free each, read with malloc_info on 2026-12-19)
and was OOMKilled at 1Gi ten times. The fix is the thread the work runs on, so the tests read that thread
(its name) for every path that reaches the handler: the host's commands, a mirrored row, and the operator
capture's append.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.handlers.work_ledger_append_thread import (
    APPEND_THREAD_PREFIX,
    on_append_thread,
    run_on_append_thread_blocking,
)
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.capture_ports import (
    accepted_ledger_appender,
    stamp_request_cells,
)
from omnimarket.work_ledger_bus.bus import (
    WorkLedgerAppendCaller,
    WorkLedgerAppendHost,
)

pytestmark = pytest.mark.unit

STATUS = (
    "2026-12-19T07:00:00Z | STATUS | lane=operator-capture | kind=decision | item=cap-1"
)


def _request() -> ModelWorkLedgerAppendRequest:
    request_id = uuid4()
    return ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=f"2026-12-19T07:00:00Z | STATUS | req={request_id}",
        requested_by_lane="lab",
        requesting_host="lab-host",
        requested_at=datetime.now(UTC),
    )


class _ThreadHandler:
    """Records the thread of every call and answers accepted."""

    host_name = "ledger"

    def __init__(self) -> None:
        self.threads: list[str] = []
        self.calls: list[UUID] = []

    def handle(
        self,
        request: ModelWorkLedgerAppendRequest,
        *,
        writer_principal: str | None = None,
    ) -> ModelWorkLedgerAppendReceipt:
        self.threads.append(threading.current_thread().name)
        self.calls.append(request.request_id)
        return ModelWorkLedgerAppendReceipt(
            request_id=request.request_id,
            status=EnumWorkLedgerAppendStatus.ACCEPTED,
            exit_code=0,
            message="appended",
            ledger_lines=[1],
            ledger_host="ledger",
            duration_ms=1,
        )


class _Bus(EventBusInmemory):
    def __init__(self) -> None:
        super().__init__(environment="local", group="ledger-thread-test")

    async def subscribe(
        self,
        topic: str,
        on_message: Callable[[Any], Awaitable[None]],
        group_id: str,
    ) -> Callable[[], Awaitable[None]]:
        return await super().subscribe(topic, on_message=on_message, group_id=group_id)


def test_every_command_the_host_appends_runs_on_the_one_append_thread() -> None:
    async def scenario() -> None:
        bus = _Bus()
        await bus.start()
        handler = _ThreadHandler()
        host = WorkLedgerAppendHost(bus, handler, writer_principals=["developer"])
        caller = WorkLedgerAppendCaller(bus, principal="developer")
        await host.start()
        await caller.start()
        try:
            # Warm the loop's default executor with idle workers: before the fix each command could run on any of them.
            await asyncio.gather(*(asyncio.to_thread(lambda: None) for _ in range(8)))
            requests = [_request() for _ in range(6)]
            for request in requests:
                await caller.append(request, timeout_s=2)
            assert handler.calls == [request.request_id for request in requests]
            assert len(set(handler.threads)) == 1
            assert handler.threads[0].startswith(APPEND_THREAD_PREFIX)
        finally:
            await caller.stop()
            await host.stop()
            await bus.close()

    asyncio.run(scenario())


def test_the_operator_capture_append_runs_on_the_append_thread_too() -> None:
    handler = _ThreadHandler()
    append = accepted_ledger_appender(
        handler, principal="dev-cli-operator", host_name="h-ledger"
    )
    landed: list[tuple[bool, str]] = []

    async def scenario() -> None:
        # The capture host calls its handler from a default-executor worker, as here.
        landed.append(await asyncio.to_thread(append, stamp_request_cells(STATUS, "x")))

    asyncio.run(scenario())
    assert landed[0][0] is True
    assert handler.threads[0].startswith(APPEND_THREAD_PREFIX)


def test_a_call_made_from_the_append_thread_runs_in_place_and_does_not_wait_on_itself() -> (
    None
):
    seen: list[bool] = []

    def inner() -> str:
        return threading.current_thread().name

    def outer() -> str:
        seen.append(on_append_thread())
        return run_on_append_thread_blocking(inner)

    name = run_on_append_thread_blocking(outer)
    assert seen == [True]
    assert name.startswith(APPEND_THREAD_PREFIX)
    assert not on_append_thread()
