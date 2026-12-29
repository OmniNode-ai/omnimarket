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
_TENANT_B = "6ea5f193-0d47-4a8f-93ac-91b6db57f6c1"
_BOUND_S = 2.0
_META = MessageMeta(partition=0, offset=7, fallback_id="evt-1", topic="source")


class _Store:
    """The settings store, holding the writer's stored bound."""

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        return {"document": {"max_unpublished_seconds": _BOUND_S}}


class _UnreadableBoundStore:
    """The settings store, holding a bound that will not read as a number."""

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        return {"document": {"max_unpublished_seconds": "not-a-number"}}


class _NoRecordStore:
    """The settings store, holding no record of the bound at all."""

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        return None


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
    """The runtime's writer class with the weekly view holding ``cells``.

    ``now`` pins the fake database's clock for the ``read_at_s`` answer, so a
    test passes the unpublished bound by advancing it instead of sleeping.
    """

    def __init__(self, cells: list[dict[str, Any]]) -> None:
        self.row = _weekly_row(cells)
        self.now: float | None = None
        runner: Any = HandlerCloudRunPrompt(publish_fn=AsyncMock())
        self.runner = runner
        self.producer = AsyncMock()
        runner._producer = self.producer

        async def execute(sql: str, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            if "read_at_s" in sql:
                read_at_s = self.now if self.now is not None else time.monotonic()
                return [{"read_at_s": read_at_s}]  # the database's time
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


def _use_store(monkeypatch: pytest.MonkeyPatch, store: object) -> None:
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_: store
    )


async def _past_the_bound(writer: _Writer, *, fails: bool) -> None:
    """Health windows, the database's clock moved past the bound, more windows."""
    writer.now = 100.0
    await _three_health_windows(writer, fails=fails)
    writer.now += _BOUND_S + 1
    await _three_health_windows(writer, fails=fails)


def _unparted_topics(writer: _Writer) -> dict[str, str]:
    """View name to topic, for the aggregates that declare no parts."""
    return {
        e.table: e.topic
        for e in writer.runner._aggregate_exposures
        if e.topic not in writer.runner._snapshot_parts
    }


def _serve_every_view(writer: _Writer) -> None:
    """Every aggregate view holds a row for whichever tenant is asked for."""
    weekly = writer.runner._db.execute

    async def execute(sql: str, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        for view, topic in _unparted_topics(writer).items():
            if f"FROM {view} " in sql:
                return [
                    {
                        "snapshot_grain": topic,
                        "tenant_id": kwargs["tenant"],
                        "latest_projection_updated_at": "2026-12-28T00:00:00+00:00",
                    }
                ]
        rows = await weekly(sql, *args, **kwargs)
        if "read_at_s" in sql:
            return rows
        return [{**row, "tenant_id": kwargs["tenant"]} for row in rows]

    writer.runner._db.execute = execute


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_with_no_broker_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        HandlerCloudRunPrompt, "kafka_bootstrap_servers", property(lambda _: "")
    )
    writer = _Writer(_cells(weeks=2, pairs=3))
    writer.runner._producer = None

    await _past_the_bound(writer, fails=False)

    assert writer.sent() == []
    status, detail = _health()
    assert status == "DEGRADED"
    assert _WEEKLY in detail


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_other_aggregates_publish_unnamed() -> (
    None
):
    writer = _Writer(_cells(weeks=2, pairs=3))
    _serve_every_view(writer)
    topics = set(_unparted_topics(writer).values())
    assert topics, "no aggregate without parts, so this case proves nothing"

    await _past_the_bound(writer, fails=False)

    sent_topics = {key.decode().split("|")[0] for key, _, _ in writer.sent()}
    assert topics <= sent_topics
    status, detail = _health()
    assert status == "HEALTHY"
    assert not [topic for topic in topics if topic in detail]


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_bound_restarts_after_a_publish() -> (
    None
):
    writer = _Writer(_cells(weeks=2, pairs=3))
    writer.now = 100.0
    writer.producer.send_and_wait.side_effect = RuntimeError("injected: broker refused")
    with pytest.raises(RuntimeError):
        await writer.publish()
    writer.producer.send_and_wait.side_effect = None
    await writer.publish()

    writer.now += _BOUND_S + 1
    writer.producer.send_and_wait.side_effect = RuntimeError("injected: broker refused")
    await _three_health_windows(writer, fails=True)

    status, detail = _health()
    assert status == "HEALTHY", "judged against the failure before the publish"
    assert _WEEKLY not in detail


@pytest.mark.asyncio
@pytest.mark.parametrize("store", [_UnreadableBoundStore(), _NoRecordStore()])
async def test_planted_oversize_quality_snapshot_with_no_bound_to_read_is_named_at_once(
    monkeypatch: pytest.MonkeyPatch, store: object
) -> None:
    _use_store(monkeypatch, store)
    writer = _Writer(_cells(weeks=2, pairs=3))
    writer.now = 100.0
    writer.producer.send_and_wait.side_effect = RuntimeError("injected: broker refused")

    await _three_health_windows(writer, fails=True)

    status, detail = _health()
    assert status == "DEGRADED"
    assert _WEEKLY in detail


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_health_names_no_per_row_delta() -> (
    None
):
    writer = _Writer([])
    [exposure, *_] = writer.runner._row_exposures
    writer.producer.send_and_wait.side_effect = RuntimeError("injected: broker refused")
    row = dict.fromkeys(exposure.columns, "x")
    writer.now = 100.0
    counters = get_projection_apply_counters()
    for window in range(6):
        if window == 3:
            writer.now += _BOUND_S + 1
        for _ in range(6):
            with pytest.raises(RuntimeError):
                await writer.runner.publish_snapshot_delta(
                    exposure,
                    op="upsert",
                    row=row,
                    source_event_id="evt-1",
                    source_topic="source",
                    source_partition=0,
                    source_offset=7,
                    tenant_id=_TENANT,
                )
        counters.record_apply("writer", "source", consumed=1, upserted=1)
        counters.close_window()

    status, detail = _health()
    assert status == "HEALTHY"
    assert exposure.topic not in detail


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_delete_sends_one_tombstone() -> None:
    writer = _Writer([])
    [exposure] = [e for e in writer.runner._aggregate_exposures if e.topic == _WEEKLY]

    assert await writer.runner.publish_snapshot_delta(
        exposure,
        op="delete",
        row=None,
        key=dict(zip(exposure.key_columns, (_WEEKLY, _TENANT), strict=True)),
        source_event_id="evt-1",
        source_topic="source",
        source_partition=0,
        source_offset=7,
        tenant_id=_TENANT,
    )

    [call] = writer.producer.send_and_wait.await_args_list
    assert call.kwargs["value"] is None
    assert call.kwargs["key"].decode() == f"{_WEEKLY}|{_TENANT}"


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_one_tenant_does_not_clear_another() -> (
    None
):
    writer = _Writer(_cells(weeks=2, pairs=3))
    _serve_every_view(writer)

    async def send(*args: Any, **kwargs: Any) -> None:
        if kwargs["key"].startswith(f"{_WEEKLY}|{_TENANT}".encode()):
            raise RuntimeError("injected: broker refused")

    writer.producer.send_and_wait.side_effect = send
    counters = get_projection_apply_counters()
    writer.now = 100.0
    for window in range(6):
        if window == 3:
            writer.now += _BOUND_S + 1
        for _ in range(6):
            with pytest.raises(RuntimeError):
                await writer.publish()
            await writer.runner._publish_aggregate_snapshots(_META, tenant=_TENANT_B)
        counters.record_apply("writer", "source", consumed=1, upserted=1)
        counters.close_window()

    status, detail = _health()
    assert status == "DEGRADED"
    assert _WEEKLY in detail


@pytest.mark.asyncio
async def test_planted_oversize_quality_snapshot_cells_as_a_list_go_out_in_parts() -> (
    None
):
    cells = _cells(weeks=2, pairs=3)
    writer = _Writer(cells)
    writer.row["cells"] = cells

    await writer.publish()

    served = [cell for _, delta, _ in writer.sent() for cell in delta["row"]["cells"]]
    assert served == cells
