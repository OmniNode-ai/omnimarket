# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28335: a record delivered twice to a totals writer is counted once.

The stand-in database below runs the upsert it is handed: the column list, the values,
the SET items of the conflict arm and its WHERE. It assumes no guard, so a writer that
drops one adds the second delivery and the test turns red.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from omnimarket.models.model_projection_delivery_context_error import (
    ProjectionDeliveryContextMissingError,
)
from omnimarket.nodes.node_projection_cost_by_repo.handlers import row_cost_by_repo
from omnimarket.nodes.node_projection_cost_by_repo.handlers.handler_cost_by_repo import (
    CostByRepoProjectionRunner,
)
from omnimarket.nodes.node_projection_skill_executions.handlers import (
    row_skill_executions,
)
from omnimarket.nodes.node_projection_skill_executions.handlers.handler_skill_executions import (
    SkillExecutionsProjectionRunner,
)
from omnimarket.projection.runner import (
    BaseProjectionRunner,
    MessageMeta,
    deterministic_correlation_id,
)

pytestmark = [pytest.mark.unit]

COST_TOPIC = "onex.evt.omnibase-infra.delegation-completed.v1"
SKILL_TOPIC = "onex.evt.omniclaude.skill-completed.v1"
MINUTE = "2026-06-30T12:00:10+00:00"
NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"

_UPSERT = re.compile(
    r"INSERT INTO (?P<table>\w+) \((?P<columns>.*?)\)\s*VALUES \((?P<values>.*?)\)\s*"
    r"ON CONFLICT \((?P<keys>.*?)\) DO UPDATE SET(?P<sets>.*?)"
    r"(?:\bWHERE\b(?P<where>.*))?$",
    re.DOTALL,
)


def _names(text: str) -> list[str]:
    return [part.strip().strip('"') for part in text.split(",")]


def _value(expression: str, params: tuple[Any, ...]) -> Any:
    array = re.fullmatch(r"ARRAY\[(.*)\]", expression)
    if array:
        return [_value(array.group(1).strip(), params)]
    bound = re.fullmatch(r"\$(\d+)(?:::(\w+))?", expression)
    assert bound, f"unread value expression {expression!r}"
    value = params[int(bound.group(1)) - 1]
    return Decimal(value) if bound.group(2) == "numeric" else value


class _UpsertStore:
    """Rows of one table, written by interpreting the upsert it is given."""

    def __init__(self) -> None:
        self.rows: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.writes = 0

    async def execute(self, sql: str, *params: Any, tenant: str | None = None) -> None:
        match = _UPSERT.search(sql.strip())
        assert match, f"not an upsert: {sql}"
        table = match["table"]
        new = {
            column: _value(expression.strip(), params)
            for column, expression in zip(
                _names(match["columns"]), match["values"].split(","), strict=True
            )
        }
        key = tuple(new[column] for column in _names(match["keys"]))
        old = self.rows.get(key)
        if old is None:
            self.writes += 1
            self.rows[key] = {**new, "updated_at": self.writes}
            return
        if match["where"] is not None:
            guard = re.fullmatch(
                rf"\s*NOT {table}\.(\w+) @> EXCLUDED\.\1\s*", match["where"]
            )
            assert guard, f"unread WHERE {match['where']!r}"
            column = guard.group(1)
            if set(new[column]) <= set(old[column]):
                return
        self.writes += 1
        updated = {**old, "updated_at": self.writes}
        for item in match["sets"].split(","):
            column, expression = (part.strip() for part in item.split("=", 1))
            if expression == "NOW()":
                continue
            added = re.fullmatch(
                rf"{table}\.{column} (?:\+|\|\|) EXCLUDED\.{column}", expression
            )
            assert added, f"unread SET item {item!r}"
            updated[column] = old[column] + new[column]
        self.rows[key] = updated


def _cost_record(**extra: Any) -> dict[str, Any]:
    return {
        "repo": "omnimarket",
        "cost_usd": "0.25",
        "tokens_input": 100,
        "tokens_output": 50,
        **extra,
    }


def _skill_record(**extra: Any) -> dict[str, Any]:
    return {
        "skill_name": "pr-review",
        "repo_id": "omnimarket",
        "status": "success",
        **extra,
    }


Writer = tuple[
    Callable[[], BaseProjectionRunner], str, Callable[..., dict[str, Any]], str, Any
]

WRITERS = [
    pytest.param(
        (CostByRepoProjectionRunner, COST_TOPIC, _cost_record, "total_tokens", 150),
        row_cost_by_repo,
        id="cost_by_repo",
    ),
    pytest.param(
        (
            SkillExecutionsProjectionRunner,
            SKILL_TOPIC,
            _skill_record,
            "completed_count",
            1,
        ),
        row_skill_executions,
        id="skill_executions",
    ),
]


def _runner(writer: Writer) -> tuple[BaseProjectionRunner, _UpsertStore]:
    runner = writer[0]()
    store = _UpsertStore()
    runner._db = cast(Any, store)
    return runner, store


def _meta(topic: str, offset: int) -> MessageMeta:
    return MessageMeta(
        partition=0,
        offset=offset,
        fallback_id=deterministic_correlation_id(topic, 0, offset),
        topic=topic,
    )


def _deliver(
    runner: BaseProjectionRunner, topic: str, data: dict[str, Any], meta: MessageMeta
) -> None:
    assert asyncio.run(runner.project_event(topic, dict(data), meta)) is True


def _move_clock(monkeypatch: pytest.MonkeyPatch, module: Any, now: datetime) -> None:
    class _Clock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> _Clock:
            return cls.fromtimestamp(now.timestamp(), tz)

    monkeypatch.setattr(module, "datetime", _Clock)


@pytest.mark.parametrize(("writer", "row_module"), WRITERS)
def test_second_delivery_totals_same_record_leaves_the_rows_as_one_delivery(
    writer: Writer, row_module: Any
) -> None:
    _, topic, record, total, one = writer
    runner, store = _runner(writer)
    data = record(emitted_at=MINUTE)

    _deliver(runner, topic, data, _meta(topic, 7))
    after_one = {key: dict(row) for key, row in store.rows.items()}
    _deliver(runner, topic, data, _meta(topic, 7))

    assert store.rows == after_one
    assert [row[total] for row in store.rows.values()] == [one]


@pytest.mark.parametrize(("writer", "row_module"), WRITERS)
def test_second_delivery_totals_two_records_of_one_minute_are_both_counted(
    writer: Writer, row_module: Any
) -> None:
    _, topic, record, total, one = writer
    runner, store = _runner(writer)
    data = record(emitted_at=MINUTE)

    _deliver(runner, topic, data, _meta(topic, 7))
    _deliver(runner, topic, data, _meta(topic, 8))
    _deliver(runner, topic, data, _meta(topic, 7))

    assert [row[total] for row in store.rows.values()] == [one * 2]


@pytest.mark.parametrize("seam", ["_envelope", "_envelope_timestamp"])
@pytest.mark.parametrize(("writer", "row_module"), WRITERS)
def test_second_delivery_totals_envelope_time_holds_the_minute_when_the_clock_moves(
    writer: Writer, row_module: Any, seam: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, topic, record, total, one = writer
    runner, store = _runner(writer)
    sent = datetime(2026, 6, 30, 12, 0, 10, tzinfo=UTC)
    stamp: Any = sent.isoformat()
    data = record(
        **{seam: {"envelope_timestamp": stamp} if seam == "_envelope" else stamp}
    )

    _move_clock(monkeypatch, row_module, sent + timedelta(minutes=1))
    _deliver(runner, topic, data, _meta(topic, 7))
    _move_clock(monkeypatch, row_module, sent + timedelta(minutes=9))
    _deliver(runner, topic, data, _meta(topic, 7))

    assert [row[total] for row in store.rows.values()] == [one]
    assert [row["snapshot_timestamp_minute"] for row in store.rows.values()] == [
        sent.replace(second=0)
    ]


@pytest.mark.parametrize(("writer", "row_module"), WRITERS)
def test_second_delivery_totals_record_with_no_identity_is_refused(
    writer: Writer, row_module: Any
) -> None:
    _, topic, record, _, _ = writer
    runner, store = _runner(writer)
    meta = MessageMeta(partition=0, offset=0, fallback_id="", topic=topic)

    with pytest.raises(ProjectionDeliveryContextMissingError):
        asyncio.run(runner.project_event(topic, record(emitted_at=MINUTE), meta))
    assert store.rows == {}


@pytest.mark.parametrize(("writer", "row_module"), WRITERS)
def test_second_delivery_totals_shim_derives_the_identity_from_the_coordinates(
    writer: Writer, row_module: Any
) -> None:
    _, topic, record, total, one = writer
    runner, store = _runner(writer)
    delivery = record(emitted_at=MINUTE, _topic=topic, _partition=0, _offset=0)

    runner.handle(dict(delivery))
    runner.handle(dict(delivery))

    (row,) = store.rows.values()
    assert row[total] == one
    assert row["applied_records"] == [deterministic_correlation_id(topic, 0, 0)]


@pytest.mark.parametrize(
    "coordinates",
    [{}, {"_partition": 0}, {"_offset": 0}],
    ids=["none", "no_offset", "no_partition"],
)
@pytest.mark.parametrize(("writer", "row_module"), WRITERS)
def test_second_delivery_totals_shim_never_reads_an_absent_coordinate_as_zero(
    writer: Writer, row_module: Any, coordinates: dict[str, int]
) -> None:
    _, topic, record, _, _ = writer
    runner, store = _runner(writer)

    with pytest.raises(ProjectionDeliveryContextMissingError):
        runner.handle(record(emitted_at=MINUTE, _topic=topic, **coordinates))
    assert store.rows == {}


@pytest.mark.parametrize("node", ["cost_by_repo", "skill_executions"])
def test_second_delivery_totals_contract_says_the_writer_is_idempotent(
    node: str,
) -> None:
    path = NODES / f"node_projection_{node}" / "contract.yaml"

    assert yaml.safe_load(path.read_text("utf-8"))["descriptor"]["idempotent"] is True
