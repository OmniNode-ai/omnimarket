# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The weekly delegation-quality snapshot goes out in parts and is reported when unpublished (OMN-28726).

These drive the runtime's own writer class through the republish call its
coalescer makes, with the database, the producer and the settings store stood
in for, and read what was handed to the producer and what the runtime's health
entry says.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import date, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiokafka.record.default_records import DefaultRecordBatchBuilder
from omnibase_infra.runtime.health.projection_apply_flow import (
    describe_projection_delta_dropped,
    evaluate_projection_apply_flow,
    projection_delta_dropped_status,
)
from omnibase_infra.runtime.observability import get_projection_apply_counters
from omnibase_infra.runtime.observability.projection_apply_counters import (
    reset_projection_apply_counters_for_test,
)

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    HandlerCloudRunPrompt,
)
from omnimarket.projection.snapshot_publisher import (
    SnapshotPayloadTooLargeError,
    resolve_snapshot_max_payload_bytes,
)

pytestmark = pytest.mark.unit

_WEEKLY = "onex.snapshot.projection.delegation.quality-weekly.v1"
_VIEW = "projection_delegation_quality_weekly"
_TENANT = "820272f9-4aaf-5add-a2df-0af942852ab2"
_BOUND_S = 2.0
_META = MessageMeta(partition=0, offset=7, fallback_id="evt-1", topic="source")


class _Store:
    """The settings store, holding the writer's stored bound."""

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        return {"document": {"max_unpublished_seconds": _BOUND_S}}


@pytest.fixture(autouse=True)
def _declared_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KAFKA_MAX_REQUEST_SIZE", raising=False)
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_: _Store()
    )
    reset_projection_apply_counters_for_test()


def _cells(weeks: int, pairs: int) -> list[dict[str, Any]]:
    """Newest week first, as the view orders them."""
    out: list[dict[str, Any]] = []
    for index in reversed(range(weeks)):
        start = date(2026, 1, 5) + timedelta(weeks=index)
        for pair in range(pairs):
            out.append(
                {
                    "iso_week": f"{start.isocalendar()[0]}-W{start.isocalendar()[1]:02d}",
                    "week_start": start.isoformat(),
                    "task_type": f"task-type-{pair:05d}",
                    "model_id": f"model-{pair:05d}",
                    "runs": 3,
                    "first_try_passes": 2,
                    "moved_down_chain": 1,
                    "first_try_pass_rate": 2 / 3,
                    "moved_down_chain_rate": 1 / 3,
                }
            )
    return out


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
    """The runtime's writer class with the weekly view holding ``cells``."""

    def __init__(self, cells: list[dict[str, Any]]) -> None:
        self.row = _weekly_row(cells)
        runner: Any = HandlerCloudRunPrompt(publish_fn=AsyncMock())
        self.runner = runner
        self.producer = AsyncMock()
        runner._producer = self.producer

        async def execute(sql: str, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            if "read_at_s" in sql:
                return [{"read_at_s": time.monotonic()}]  # the database's time
            return [dict(self.row)] if f"FROM {_VIEW} " in sql else []

        runner._db = AsyncMock()
        runner._db.execute = execute

    async def publish(self) -> None:
        await self.runner._publish_aggregate_snapshots(_META, tenant=_TENANT)

    def sent(self) -> list[tuple[bytes, dict[str, Any], int]]:
        out = []
        for call in self.producer.send_and_wait.await_args_list:
            value, key = call.kwargs["value"], call.kwargs["key"]
            size = DefaultRecordBatchBuilder.estimate_size_in_bytes(
                key, value, call.kwargs["headers"]
            )
            out.append((key, json.loads(value), size))
        return out


def _health() -> tuple[str, str]:
    counters = get_projection_apply_counters()
    verdict = evaluate_projection_apply_flow(
        windows=counters.retained_windows(),
        registered_projections=counters.registered_projections(),
    )
    return (
        projection_delta_dropped_status(verdict),
        describe_projection_delta_dropped(verdict),
    )


async def _three_health_windows(writer: _Writer, *, fails: bool) -> None:
    """Six republish passes in each of three closed health windows."""
    counters = get_projection_apply_counters()
    for _ in range(3):
        for _ in range(6):
            if fails:
                with pytest.raises((RuntimeError, SnapshotPayloadTooLargeError)):
                    await writer.publish()
            else:
                await writer.publish()
        counters.record_apply("writer", "source", consumed=1, upserted=1)
        counters.close_window()


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_goes_out_in_parts_under_the_limit() -> (
    None
):
    cells = _cells(weeks=40, pairs=150)
    writer = _Writer(cells)
    limit = resolve_snapshot_max_payload_bytes()
    assert len(writer.row["cells"].encode()) > limit, "the planted row is not oversize"

    await writer.publish()

    sent = writer.sent()
    assert max(size for _, _, size in sent) <= limit
    keys = [key for key, _, _ in sent]
    assert len(set(keys)) == len(keys) == 40, "one record per week, one key each"
    served: list[dict[str, Any]] = []
    total = 0
    for key, delta, _ in sent:
        row = delta["row"]
        weeks = {cell["week_start"] for cell in row["cells"]}
        assert weeks == {row["week_start"]}
        assert key.decode() == f"{_WEEKLY}|{_TENANT}|{row['week_start']}"
        assert delta["key"] == [_WEEKLY, _TENANT, row["week_start"]]
        assert row["total_runs"] == sum(c["runs"] for c in row["cells"])
        assert row["latest_projection_updated_at"] == "2026-12-28T00:00:00+00:00"
        served.extend(row["cells"])
        total += row["total_runs"]
    assert served == cells, "every week is published and no figure changes"
    assert total == writer.row["total_runs"]


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_with_no_runs_is_still_published() -> (
    None
):
    writer = _Writer([])
    await writer.publish()
    [(key, delta, _)] = writer.sent()
    assert key.decode().startswith(f"{_WEEKLY}|{_TENANT}|")
    assert delta["row"]["cells"] == []
    assert delta["row"]["total_runs"] == 0


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_unpublished_past_its_bound_is_named() -> (
    None
):
    writer = _Writer(_cells(weeks=2, pairs=3))
    writer.producer.send_and_wait.side_effect = RuntimeError("injected: broker refused")

    await _three_health_windows(writer, fails=True)
    status, detail = _health()
    assert status == "HEALTHY", "named before its bound"
    assert _WEEKLY not in detail

    await asyncio.sleep(_BOUND_S + 0.1)
    await _three_health_windows(writer, fails=True)
    status, detail = _health()
    assert status == "DEGRADED"
    assert _WEEKLY in detail
    assert _TENANT not in detail


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_week_that_cannot_fit_is_named() -> (
    None
):
    """One week alone over the limit: the other weeks still go out, and the health page says so."""
    newest = [
        {**c, "week_start": "2027-01-04", "iso_week": "2027-W01"}
        for c in _cells(weeks=1, pairs=5000)
    ]
    older = _cells(weeks=2, pairs=3)
    writer = _Writer(newest + older)
    with pytest.raises(SnapshotPayloadTooLargeError):
        await writer.publish()
    assert sorted(d["row"]["week_start"] for _, d, _ in writer.sent()) == sorted(
        {c["week_start"] for c in older}
    )

    await asyncio.sleep(_BOUND_S + 0.1)
    await _three_health_windows(writer, fails=True)
    status, detail = _health()
    assert status == "DEGRADED"
    assert _WEEKLY in detail


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_that_publishes_is_never_named() -> (
    None
):
    writer = _Writer(_cells(weeks=40, pairs=150))
    await _three_health_windows(writer, fails=False)
    status, detail = _health()
    assert status == "HEALTHY"
    assert _WEEKLY not in detail
