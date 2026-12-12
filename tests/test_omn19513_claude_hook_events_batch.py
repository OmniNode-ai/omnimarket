# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19513: the hook-event writer inserts what one poll delivered in one statement.

On the dev lane the projection drained about 2.8k events an hour against about
3.5k arriving. The runtime hands the writer one message per call and runs up to
``max_in_flight_records`` calls at once, each of which cost a parent lookup, an
event insert and a span upsert of its own. The writer now coalesces the calls in
flight into one batch: one parent lookup, one event insert and one span upsert
for the lot, with the same rows as the one-at-a-time path.

The exemplar is ``test_omn19513_claude_hook_events_projection.py``, whose
in-memory tables and fixtures this reuses.
"""

from __future__ import annotations

import copy
import threading
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_projection_claude_hook_events.handlers import (
    handler_claude_hook_events_writer as writer_module,
)
from omnimarket.nodes.node_projection_claude_hook_events.handlers.handler_claude_hook_events_writer import (
    ClaudeHookEventsProjectionWriter,
)
from tests.test_omn19513_claude_hook_events_projection import (
    _deliver,
    _InMemoryHookTables,
    _scenario_events,
)

pytestmark = pytest.mark.unit


class _CountingTables(_InMemoryHookTables):
    def __init__(self) -> None:
        super().__init__()
        self.statements: list[str] = []

    async def execute(self, query: str, *params: Any) -> list[dict[str, Any]]:
        self.statements.append(query)
        return await super().execute(query, *params)

    def count(self, statement: str) -> int:
        return sum(1 for seen in self.statements if seen is statement)


def _batching_writer(tables: _CountingTables) -> ClaudeHookEventsProjectionWriter:
    writer = ClaudeHookEventsProjectionWriter(batch_window_seconds=0.5)
    writer._db = tables  # type: ignore[assignment]
    return writer


def _deliver_together(
    writer: ClaudeHookEventsProjectionWriter, events: list[dict[str, Any]]
) -> list[dict[str, Any] | BaseException]:
    """Deliver every event on a thread of its own, as the runtime's workers do."""
    outcomes: list[dict[str, Any] | BaseException] = [{} for _ in events]
    start = threading.Barrier(len(events))

    def run(index: int) -> None:
        start.wait()
        try:
            outcomes[index] = _deliver(writer, copy.deepcopy(events[index]))
        except BaseException as exc:  # the test reads what the runtime would
            outcomes[index] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(events))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return outcomes


def test_events_in_flight_together_are_written_by_one_insert_statement() -> None:
    events = _scenario_events("subagent_tree")[:12]
    assert len(events) > 4
    tables = _CountingTables()

    outcomes = _deliver_together(_batching_writer(tables), events)

    assert all(isinstance(o, dict) for o in outcomes), outcomes
    assert len(tables.events) == len(events)
    assert tables.count(writer_module._INSERT_EVENTS_BATCH) <= 2
    assert tables.count(writer_module._INSERT_EVENT) == 0


def test_a_batch_writes_the_rows_the_one_at_a_time_path_writes() -> None:
    events = _scenario_events("subagent_tree")

    batched = _CountingTables()
    _deliver_together(_batching_writer(batched), events)

    serial = _InMemoryHookTables()
    writer = ClaudeHookEventsProjectionWriter(batch_window_seconds=0.0)
    writer._db = serial  # type: ignore[assignment]
    for event in events:
        _deliver(writer, copy.deepcopy(event))

    assert batched.event_rows_as_contract_json() == serial.event_rows_as_contract_json()
    assert batched.span_rows_as_contract_json() == serial.span_rows_as_contract_json()


def test_each_message_in_a_batch_reports_its_own_row_count() -> None:
    events = _scenario_events("subagent_tree")[:6]
    outcomes = _deliver_together(_batching_writer(_CountingTables()), events)

    for event, outcome in zip(events, outcomes, strict=True):
        assert isinstance(outcome, dict)
        assert outcome["event_id"] == str(event["event_id"])
        assert outcome["rows_upserted"] >= 1
        assert outcome["event_inserted"] is True


def test_a_malformed_event_fails_alone_and_its_neighbours_are_written() -> None:
    events = _scenario_events("subagent_tree")[:4]
    bad = copy.deepcopy(events[1])
    bad["payload"] = {"an_undeclared_content_key": "x"}
    events = [events[0], bad, events[2], events[3]]
    tables = _CountingTables()

    outcomes = _deliver_together(_batching_writer(tables), events)

    assert isinstance(outcomes[1], ValidationError)
    assert all(isinstance(outcomes[i], dict) for i in (0, 2, 3))
    assert len(tables.events) == 3


def test_a_redelivered_event_attests_a_skipped_noop_instead_of_an_error() -> None:
    """The 75 'wrote zero rows' ERRORs in 20 minutes were redeliveries."""
    event = next(
        e
        for e in _scenario_events("subagent_tree")
        if e["hook_event_name"] not in {"SubagentStart", "SubagentStop"}
        and not e.get("agent_id")
    )
    tables = _CountingTables()
    writer = _batching_writer(tables)
    writer._batch_window_seconds = 0.0

    first = _deliver(writer, copy.deepcopy(event))
    again = _deliver(writer, copy.deepcopy(event))

    assert first["rows_upserted"] >= 1
    assert again["rows_upserted"] == 0
    assert again["event_inserted"] is False
    assert again["projection_noop_reason"] == "skipped"
    assert "projection_noop_reason" not in first
