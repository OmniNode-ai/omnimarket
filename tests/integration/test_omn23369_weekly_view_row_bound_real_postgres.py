# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-23369: the weekly delegation-quality view serves a row that fits one record.

The writer publishes the view's one row per tenant as one Kafka record. The view
serves the newest 8 ISO weeks of the tenant, keeps the 100 busiest task type and
model pairs of those weeks and folds the others into one pair, and cuts a task
type or model name to 120 characters. ``total_runs`` still counts every week.
WHICH DATABASE: the OMN-21970 module's postgres fixture.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    DelegationProjectionWriter,
)
from tests.integration.test_omn23369_oversize_view_republish_real_postgres import _Db
from tests.test_omn21970_daily_and_cursor_real_postgres import (
    _Postgres,
    _provisioned,
)
from tests.test_omn21970_daily_and_cursor_real_postgres import postgres as postgres
from tests.test_omn26623_delegation_quality_weekly_real_postgres import (
    _postgres_cells,
)

pytestmark = pytest.mark.integration

_TENANT = UUID("0af28cd0-0654-42e0-a050-358ee8240940")
_OTHER = UUID("11111111-2222-4333-8444-555555555555")
_WEEKLY = "onex.snapshot.projection.delegation.quality-weekly.v1"
_LIMIT_BYTES = 1_048_576
_OTHER_TASKS = "other task types"
_OTHER_MODELS = "other models"
# A Wednesday, so a shift of whole weeks stays inside its ISO week.
_NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


class _SizedProducer:
    """The bytes of every record sent, by topic."""

    def __init__(self) -> None:
        self.sent: dict[str, int] = {}

    async def send_and_wait(self, topic: str, **kwargs: Any) -> None:
        self.sent[topic] = len(kwargs.get("value") or b"")


async def _plant(
    admin: Any,
    *,
    task: str,
    model: str | None,
    weeks_ago: int = 0,
    runs: int = 1,
    passed: bool = True,
    moved: bool = False,
    tenant: UUID = _TENANT,
    tag: str = "",
) -> None:
    """``runs`` recorded runs of one task type and model in one week."""
    history: list[dict[str, Any]] = [
        {
            "model_id": model,
            "attempt_kind": "first_try",
            "quality_gate_passed": passed,
        }
    ]
    if moved:
        history.append({"model_id": "next-rung", "attempt_kind": "escalation"})
    at = _NOW - timedelta(weeks=weeks_ago)
    await admin.execute(
        "INSERT INTO delegation_events "
        "(correlation_id, tenant_id, task_type, delegated_to, model_name, "
        "data_source, terminal_ok, attempt_history, created_at, written_at) "
        "SELECT $1 || g::text, $2, $3, 'planted', 'planted', 'real', true, "
        "$4::jsonb, $5, $5 FROM generate_series(1, $6::int) AS g",
        f"{tag}-{tenant}-{task[:40]}-{model and model[:40]}-{weeks_ago}-",
        tenant,
        task,
        json.dumps(history),
        at,
        runs,
    )


async def _plant_pairs(
    admin: Any,
    pairs: int,
    *,
    weeks: int,
    task_suffix: str = "",
    model_suffix: str = "",
) -> None:
    """One run of each of ``pairs`` pairs in each of ``weeks`` weeks."""
    await admin.execute(
        "INSERT INTO delegation_events "
        "(correlation_id, tenant_id, task_type, delegated_to, model_name, "
        "data_source, terminal_ok, attempt_history, created_at, written_at) "
        "SELECT 'pairs-' || w || '-' || p, $1, 'task-' || lpad(p::text, 5, '0') || $4, "
        "'planted', 'planted', 'real', true, "
        "jsonb_build_array(jsonb_build_object("
        "'model_id', 'model-' || lpad(p::text, 5, '0') || $5, "
        "'attempt_kind', 'first_try', 'quality_gate_passed', true)), "
        "$6::timestamptz - make_interval(weeks => w), "
        "$6::timestamptz - make_interval(weeks => w) "
        "FROM generate_series(0, $3::int - 1) AS w, "
        "generate_series(1, $2::int) AS p",
        _TENANT,
        pairs,
        weeks,
        task_suffix,
        model_suffix,
        _NOW,
    )


async def _publish(admin: Any) -> dict[str, int]:
    """One republish through the runtime writer, with its own size guard."""
    runner: Any = DelegationProjectionWriter.runner_type(publish_fn=AsyncMock())
    runner._db = _Db(admin)
    runner._producer = producer = _SizedProducer()
    runner._coalescer.window_s = 0.05
    meta = MessageMeta(topic="t", partition=0, offset=0, fallback_id="planted")
    runner._coalescer.mark_dirty(meta, tenant=str(_TENANT))
    await asyncio.wait_for(runner._coalescer._task, timeout=60)
    return producer.sent


def _weekly_size(sent: dict[str, int]) -> int:
    sizes = [size for topic, size in sent.items() if _WEEKLY in topic]
    assert len(sizes) == 1, f"the weekly row was not published: {sorted(sent)}"
    return sizes[0]


def _iso_week(weeks_ago: int) -> str:
    year, week, _ = (_NOW - timedelta(weeks=weeks_ago)).isocalendar()
    return f"{year}-W{week:02d}"


def _week_figures(cells: list[dict[str, Any]]) -> dict[str, tuple[int, int, int]]:
    figures: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for cell in cells:
        figure = figures[cell["iso_week"]]
        figure[0] += cell["runs"]
        figure[1] += cell["first_try_passes"]
        figure[2] += cell["moved_down_chain"]
    return {week: (f[0], f[1], f[2]) for week, f in figures.items()}


def _pairs(cells: list[dict[str, Any]]) -> set[tuple[str | None, str | None]]:
    return {(cell["task_type"], cell["model_id"]) for cell in cells}


async def _total_runs(admin: Any, tenant: UUID = _TENANT) -> int:
    return int(
        await admin.fetchval(
            "SELECT total_runs FROM projection_delegation_quality_weekly "
            "WHERE tenant_id = $1",
            tenant,
        )
    )


@pytest.mark.asyncio
async def test_a_weekly_row_over_the_record_limit_is_published(
    postgres: _Postgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    """60 weeks by 120 pairs is over 1 MiB unbounded; it is published."""
    monkeypatch.delenv("KAFKA_MAX_REQUEST_SIZE", raising=False)
    async with _provisioned(postgres) as (admin, _schema):
        await _plant_pairs(admin, 120, weeks=60)
        size = _weekly_size(await _publish(admin))

    assert size < _LIMIT_BYTES


@pytest.mark.asyncio
async def test_the_worst_names_and_pair_count_still_fit_one_record(
    postgres: _Postgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many pairs, each with long four-byte names, in every served week."""
    monkeypatch.delenv("KAFKA_MAX_REQUEST_SIZE", raising=False)
    async with _provisioned(postgres) as (admin, _schema):
        await _plant_pairs(
            admin,
            300,
            weeks=10,
            task_suffix="\U0001f600" * 600,
            model_suffix="\U0001f680" * 600,
        )
        size = _weekly_size(await _publish(admin))
        # Read the view itself: the projection reader reads it more than once.
        cells = json.loads(
            await admin.fetchval(
                "SELECT cells FROM projection_delegation_quality_weekly "
                "WHERE tenant_id = $1",
                _TENANT,
            )
        )

    assert size < _LIMIT_BYTES
    assert max(len(cell["task_type"]) for cell in cells) == 120
    assert max(len(cell["model_id"]) for cell in cells) == 120


@pytest.mark.asyncio
async def test_the_newest_eight_weeks_are_served_and_total_runs_counts_all(
    postgres: _Postgres,
) -> None:
    async with _provisioned(postgres) as (admin, schema):
        for weeks_ago in range(12):
            await _plant(admin, task="code", model="m", weeks_ago=weeks_ago)
        cells = await _postgres_cells(postgres, schema)
        total = await _total_runs(admin)

    assert {cell["iso_week"] for cell in cells} == {_iso_week(n) for n in range(8)}
    assert sum(cell["runs"] for cell in cells) == 8
    assert total == 12


@pytest.mark.asyncio
async def test_the_window_ends_at_each_tenants_own_last_week(
    postgres: _Postgres,
) -> None:
    async with _provisioned(postgres) as (admin, schema):
        await _plant(admin, task="code", model="m", weeks_ago=0)
        await _plant(admin, task="code", model="m", weeks_ago=20, tenant=_OTHER)
        await _plant(admin, task="code", model="m", weeks_ago=27, tenant=_OTHER)
        cells = await _postgres_cells(postgres, schema, _OTHER)

    weeks = {cell["iso_week"] for cell in cells}
    assert weeks == {_iso_week(n) for n in range(20, 28)}
    assert sum(cell["runs"] for cell in cells) == 2


@pytest.mark.asyncio
async def test_a_tenant_with_a_short_history_gets_no_week_before_its_first(
    postgres: _Postgres,
) -> None:
    async with _provisioned(postgres) as (admin, schema):
        await _plant(admin, task="code", model="m", weeks_ago=2)
        await _plant(admin, task="code", model="m", weeks_ago=0)
        cells = await _postgres_cells(postgres, schema)

    assert {cell["iso_week"] for cell in cells} == {_iso_week(n) for n in range(3)}


@pytest.mark.asyncio
async def test_one_hundred_pairs_are_all_named(postgres: _Postgres) -> None:
    async with _provisioned(postgres) as (admin, schema):
        await _plant_pairs(admin, 100, weeks=1)
        cells = await _postgres_cells(postgres, schema)

    assert _pairs(cells) == {(f"task-{n:05d}", f"model-{n:05d}") for n in range(1, 101)}


@pytest.mark.asyncio
async def test_the_pairs_past_one_hundred_fold_into_one_and_each_week_keeps_its_figures(
    postgres: _Postgres,
) -> None:
    async with _provisioned(postgres) as (admin, schema):
        # 100 busy pairs, then 5 quiet ones that do not all pass and move down.
        for n in range(100):
            await _plant(admin, task="code", model=f"busy-{n:03d}", runs=2)
            await _plant(admin, task="code", model=f"busy-{n:03d}", weeks_ago=1)
        for n in range(5):
            await _plant(
                admin,
                task="chat",
                model=f"quiet-{n}",
                weeks_ago=1,
                passed=False,
                moved=True,
            )
        cells = await _postgres_cells(postgres, schema)

    assert _week_figures(cells) == {
        _iso_week(0): (200, 200, 0),
        _iso_week(1): (105, 100, 5),
    }
    assert len(_pairs(cells)) == 101
    other = {
        cell["iso_week"]: cell
        for cell in cells
        if (cell["task_type"], cell["model_id"]) == (_OTHER_TASKS, _OTHER_MODELS)
    }
    assert other[_iso_week(1)]["runs"] == 5
    assert other[_iso_week(1)]["first_try_pass_rate"] == 0
    assert other[_iso_week(1)]["moved_down_chain_rate"] == 1
    assert other[_iso_week(0)]["runs"] == 0
    assert other[_iso_week(0)]["first_try_pass_rate"] is None


@pytest.mark.asyncio
async def test_a_pair_is_ranked_by_its_runs_over_the_served_weeks(
    postgres: _Postgres,
) -> None:
    """The last pair by name is the busiest only when its weeks are added up."""
    async with _provisioned(postgres) as (admin, schema):
        for n in range(100):
            await _plant(admin, task="code", model=f"m-{n:03d}", runs=3)
        for weeks_ago in range(2):
            await _plant(admin, task="zzz", model="z", weeks_ago=weeks_ago, runs=2)
        # Many runs, all before the served weeks: they do not rank the pair.
        await _plant(admin, task="old", model="o", weeks_ago=30, runs=50)
        await _plant(admin, task="old", model="o", runs=1)
        cells = await _postgres_cells(postgres, schema)

    pairs = _pairs(cells)
    assert ("zzz", "z") in pairs
    assert ("old", "o") not in pairs
    assert ("code", "m-099") not in pairs
    assert ("code", "m-098") in pairs


@pytest.mark.asyncio
async def test_equal_pairs_are_kept_in_name_order_with_unnamed_first(
    postgres: _Postgres,
) -> None:
    async with _provisioned(postgres) as (admin, schema):
        await _plant(admin, task="code", model=None)
        for n in range(101):
            await _plant(admin, task="code", model=f"m-{n:03d}")
        cells = await _postgres_cells(postgres, schema)

    pairs = _pairs(cells)
    assert ("code", None) in pairs
    assert ("code", "m-098") in pairs
    assert ("code", "m-099") not in pairs
    assert ("code", "m-100") not in pairs


@pytest.mark.asyncio
async def test_a_pair_seen_only_before_the_served_weeks_is_not_listed(
    postgres: _Postgres,
) -> None:
    async with _provisioned(postgres) as (admin, schema):
        await _plant(admin, task="code", model="now")
        await _plant(admin, task="code", model="eighth-week", weeks_ago=7)
        await _plant(admin, task="code", model="ninth-week", weeks_ago=8)
        cells = await _postgres_cells(postgres, schema)

    assert _pairs(cells) == {("code", "now"), ("code", "eighth-week")}


@pytest.mark.asyncio
async def test_each_tenant_ranks_its_own_pairs(postgres: _Postgres) -> None:
    async with _provisioned(postgres) as (admin, schema):
        for n in range(100):
            await _plant(admin, task="code", model=f"m-{n:03d}", runs=5)
        await _plant(admin, task="chat", model="small", tenant=_OTHER)
        # Another tenant's runs of the same names do not rank this tenant's pair.
        await _plant(admin, task="zzz", model="z")
        await _plant(admin, task="zzz", model="z", runs=50, tenant=_OTHER)
        cells = await _postgres_cells(postgres, schema, _OTHER)
        own = await _postgres_cells(postgres, schema)

    assert _pairs(cells) == {("chat", "small"), ("zzz", "z")}
    assert ("zzz", "z") not in _pairs(own)


@pytest.mark.asyncio
async def test_a_task_type_or_model_alone_does_not_join_two_pairs(
    postgres: _Postgres,
) -> None:
    """One task type on many models, one model on many task types: each counts alone."""
    async with _provisioned(postgres) as (admin, schema):
        for n in range(100):
            await _plant(admin, task="code", model=f"m-{n:03d}", runs=2)
        for n in range(3):
            await _plant(admin, task="code", model=f"rare-{n}")
            await _plant(admin, task=f"rare-{n}", model="m-000")
        cells = await _postgres_cells(postgres, schema)
        day = date.fromisocalendar(*_NOW.isocalendar()[:2], 1)

    assert {cell["week_start"] for cell in cells} == {day.isoformat()}
    pairs = _pairs(cells)
    assert len(pairs) == 101
    assert not any(str(task).startswith("rare") for task, _model in pairs)
    assert not any(str(model).startswith("rare") for _task, model in pairs)
