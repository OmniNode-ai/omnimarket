# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The weekly delegation-quality snapshot stays within the message limit (OMN-26623).

S1 a row over the limit is not published, or publishes over it;
S2 a week is served in part, so a pair that had runs reads "no runs";
S3 the newest week is left out in place of the oldest, or a served figure changes;
S4 a row within the limit is altered;
S5 a publish refused for size is tried again, or leaves no typed failure.

These drive the runtime's own runner class, with the producer and the database
stood in for, and read what was handed to each.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiokafka.errors import MessageSizeTooLargeError
from aiokafka.record.default_records import DefaultRecordBatchBuilder

from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    HandlerCloudRunPrompt,
)
from omnimarket.projection.snapshot_publisher import (
    resolve_snapshot_max_payload_bytes,
)

pytestmark = pytest.mark.unit

_WEEKLY = "onex.snapshot.projection.delegation.quality-weekly.v1"
_TENANT = "820272f9-4aaf-5add-a2df-0af942852ab2"
_PAIRS = 60
_META = MessageMeta(partition=0, offset=7, fallback_id="evt-1", topic="source")


@pytest.fixture(autouse=True)
def _declared_limit_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KAFKA_MAX_REQUEST_SIZE", raising=False)


def _week(index: int) -> list[dict[str, Any]]:
    start = date(2026, 1, 5) + timedelta(weeks=index)
    return [
        {
            "iso_week": f"{start.isocalendar()[0]}-W{start.isocalendar()[1]:02d}",
            "week_start": start.isoformat(),
            "task_type": f"task-type-{pair:03d}",
            "model_id": f"model-{pair:03d}",
            "runs": 3,
            "first_try_passes": 2,
            "moved_down_chain": 1,
            "first_try_pass_rate": 2 / 3,
            "moved_down_chain_rate": 1 / 3,
        }
        for pair in range(_PAIRS)
    ]


def _cells(weeks: int) -> list[dict[str, Any]]:
    """Newest week first, as the view orders them."""
    return [cell for index in reversed(range(weeks)) for cell in _week(index)]


def _weekly_row(cells: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "snapshot_grain": _WEEKLY,
        "tenant_id": _TENANT,
        # The driver hands a JSONB column back as text.
        "cells": json.dumps(cells),
        "total_runs": sum(c["runs"] for c in cells),
        "latest_projection_updated_at": "2026-12-28T00:00:00+00:00",
    }


class _Writer:
    def __init__(self, weekly: dict[str, Any]) -> None:
        self.publish_fn = AsyncMock()
        runner: Any = HandlerCloudRunPrompt(publish_fn=self.publish_fn)
        self.runner = runner
        self.producer = AsyncMock()
        runner._producer = self.producer
        self.weekly_reads = 0

        async def _execute(sql: str, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            if args[0] == _WEEKLY:
                self.weekly_reads += 1
                return [dict(weekly)]
            return [{"snapshot_grain": args[0], "tenant_id": args[1]}]

        runner._db = AsyncMock()
        runner._db.execute = _execute

    def weekly_sends(self) -> list[Any]:
        return [
            call
            for call in self.producer.send_and_wait.await_args_list
            if call.args[0].endswith(_WEEKLY)
        ]

    def published_row(self) -> dict[str, Any]:
        (call,) = self.weekly_sends()
        row: dict[str, Any] = json.loads(call.kwargs["value"])["row"]
        return row

    def dead_letters(self) -> list[tuple[str, dict[str, Any]]]:
        return [
            (call.args[0], json.loads(call.args[1]))
            for call in self.publish_fn.await_args_list
        ]

    async def republish_window(self, seconds: float) -> None:
        """Run the runtime's republish loop, as it runs off the commit path."""
        coalescer = self.runner._coalescer
        coalescer.window_s = 0.01
        coalescer.enable()
        coalescer.mark_dirty(_META, tenant=_TENANT)
        await asyncio.sleep(seconds)
        if coalescer._task is not None:
            coalescer._task.cancel()


@pytest.mark.asyncio
async def test_a_row_over_the_limit_publishes_its_newest_whole_weeks() -> None:
    weeks = 120
    cells = _cells(weeks)
    row = _weekly_row(cells)
    limit = resolve_snapshot_max_payload_bytes()
    assert len(row["cells"].encode()) > limit, "the control row is not over the limit"
    writer = _Writer(row)

    await writer.runner._publish_aggregate_snapshots(_META, tenant=_TENANT)

    (call,) = writer.weekly_sends()
    size = DefaultRecordBatchBuilder.estimate_size_in_bytes(
        call.kwargs["key"], call.kwargs["value"], call.kwargs["headers"]
    )
    assert size <= limit
    published = writer.published_row()
    served = published["cells"]
    kept = len(served) // _PAIRS
    assert 8 <= kept < weeks
    # Every served figure is the recorded one, newest weeks, each of them whole.
    assert served == cells[: kept * _PAIRS]
    assert published["total_runs"] == sum(c["runs"] for c in served)
    # One more week would not have fitted.
    one_week = len(json.dumps(_week(0)).encode())
    assert size + one_week > limit
    assert writer.dead_letters() == []


@pytest.mark.asyncio
async def test_a_row_within_the_limit_is_published_as_read() -> None:
    cells = _cells(4)
    writer = _Writer(_weekly_row(cells))

    await writer.runner._publish_aggregate_snapshots(_META, tenant=_TENANT)

    published = writer.published_row()
    assert published["cells"] == cells
    assert published["total_runs"] == sum(c["runs"] for c in cells)


@pytest.mark.asyncio
async def test_a_refused_publish_is_one_typed_failure_and_is_not_retried() -> None:
    # One week alone over the limit: there is no smaller row to serve.
    cell = dict(_week(0)[0], task_type="t" * resolve_snapshot_max_payload_bytes())
    writer = _Writer(_weekly_row([cell]))

    await writer.republish_window(0.5)

    assert writer.weekly_reads == 1, "the refused publish was tried again"
    assert writer.weekly_sends() == []
    ((topic, record),) = writer.dead_letters()
    assert topic.endswith("onex.dlq.omnimarket.projection-delegation-malformed.v1")
    refusal = record["original_message"]
    assert refusal["snapshot_topic"] == _WEEKLY
    assert refusal["tenant_id"] == _TENANT
    assert (
        f"over the {resolve_snapshot_max_payload_bytes():,}-byte" in refusal["reason"]
    )


@pytest.mark.asyncio
async def test_a_producer_refusal_for_size_is_not_retried() -> None:
    writer = _Writer(_weekly_row(_cells(1)))

    async def _send(topic: str, **kwargs: Any) -> None:
        if topic.endswith(_WEEKLY):
            raise MessageSizeTooLargeError("refused by the producer")

    writer.producer.send_and_wait = AsyncMock(side_effect=_send)

    await writer.republish_window(0.3)

    assert writer.weekly_reads == 1
    assert len(writer.dead_letters()) == 1


@pytest.mark.asyncio
async def test_control_an_unknown_publish_fault_is_still_retried() -> None:
    writer = _Writer(_weekly_row(_cells(1)))

    async def _send(topic: str, **kwargs: Any) -> None:
        if topic.endswith(_WEEKLY):
            raise ConnectionError("broker away")

    writer.producer.send_and_wait = AsyncMock(side_effect=_send)

    await writer.republish_window(0.3)

    assert writer.weekly_reads > 1
    assert writer.dead_letters() == []
