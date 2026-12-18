# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19513: the runtime admits the hook-event writer for batched delivery.

The runtime (omnibase_infra) admits a projection handler one message at a time
when ``getattr(handler, "onex_projection_single_loop_database", False)`` is
falsy and the handler has ``db`` with callable ``connect`` and ``close``.
Without the class attribute, every batch of ``ClaudeHookEventsProjectionWriter``
is a batch of one. The fix is the class attribute
``onex_projection_single_loop_database = True``.
"""

from __future__ import annotations

import asyncio
import copy
from concurrent.futures import ThreadPoolExecutor

import pytest

from omnimarket.nodes.node_projection_claude_hook_events.handlers import (
    handler_claude_hook_events_writer as writer_module,
)
from omnimarket.nodes.node_projection_claude_hook_events.handlers.handler_claude_hook_events_writer import (
    ClaudeHookEventsProjectionWriter,
)
from tests.test_omn19513_claude_hook_events_batch import (
    _batching_writer,
    _CountingTables,
)
from tests.test_omn19513_claude_hook_events_projection import (
    _deliver,
    _scenario_events,
)

pytestmark = pytest.mark.unit


def _runtime_serializes(handler: object) -> bool:
    """Copy of the runtime predicate: True means the runtime admits one message at a time."""
    if getattr(handler, "onex_projection_single_loop_database", False):
        return False
    db = getattr(handler, "db", None)
    if db is None:
        return False
    return callable(getattr(db, "connect", None)) and callable(
        getattr(db, "close", None)
    )


def test_the_class_declares_onex_projection_single_loop_database_is_true() -> None:
    assert ClaudeHookEventsProjectionWriter.onex_projection_single_loop_database is True


def test_runtime_does_not_serialize_a_writer_with_the_attribute() -> None:
    writer = _batching_writer(_CountingTables())
    assert _runtime_serializes(writer) is False


def test_records_in_flight_reach_the_writer_as_one_batch() -> None:
    """Admit 12 records (the scenario holds 14; the runtime bound is 16) as the runtime does, then count the insert statements."""
    events = _scenario_events("subagent_tree")[:12]
    assert len(events) == 12
    tables = _CountingTables()
    writer = _batching_writer(tables)
    writer._batch_window_seconds = 0.3

    async def run() -> None:
        lock = asyncio.Lock()
        pool = ThreadPoolExecutor(max_workers=16)
        loop = asyncio.get_running_loop()

        async def one(event: dict) -> None:
            if _runtime_serializes(writer):
                async with lock:
                    await loop.run_in_executor(
                        pool, _deliver, writer, copy.deepcopy(event)
                    )
            else:
                await loop.run_in_executor(pool, _deliver, writer, copy.deepcopy(event))

        await asyncio.gather(*(one(event) for event in events))
        pool.shutdown()

    asyncio.run(run())

    assert len(tables.events) == 12
    assert tables.count(writer_module._INSERT_EVENTS_BATCH) <= 2
    assert tables.count(writer_module._INSERT_EVENT) == 0
