# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19812: a flow window with no consumer deltas is an expected no-op.

A runtime with no attached consumer subscription still carries a flow window on
its heartbeat, with an empty ``consumer_deltas``. No flow row is owed for it, so
the writer must say so under the runtime's no-op key. Without that the runtime
logs "Projection handler wrote zero rows" once per heartbeat interval. The
assertions read the writer's result through the runtime's own classifier.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from omnibase_infra.handlers.projection_noop_classification import (
    read_attested_noop_reason,
)

from omnimarket.nodes.node_projection_consumer_flow.handlers.handler_consumer_flow_runner import (
    ConsumerFlowProjectionWriter,
)

_T0 = datetime(2026, 8, 27, 12, 0, 0, tzinfo=UTC)
_TOPIC = "onex.evt.platform.node-heartbeat.v1"  # onex-topic-allow: the writer's subscribed topic
_NODE_ID = uuid4()


class _Adapter:
    """Records statements and accepts no flow row."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def execute(self, query: str, *params: Any) -> list[dict[str, Any]]:
        self.statements.append(query)
        if "SELECT COUNT(*)" in query:
            return [
                {"ordinal": ordinal, "window_count": 0, "produced": 0}
                for ordinal in range(1, len(params[0]) + 1)
            ]
        if "MAX(ingest_sequence)" in query:
            return [{"last_sequence": None}]
        return []


@pytest.fixture
def writer(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[ConsumerFlowProjectionWriter]:
    monkeypatch.setenv("OMNIDASH_ANALYTICS_DB_URL", "postgresql://fixture/db")
    instance = ConsumerFlowProjectionWriter()
    monkeypatch.setattr(instance, "_db", _Adapter())
    monkeypatch.setattr(instance, "_snapshot_exposure", None)
    yield instance
    instance.close_dispatch()


def _heartbeat(
    *, consumers: int = 0, produced: int = 0, window: bool = True
) -> dict[str, Any]:
    if not window:
        return {"_topic": _TOPIC}
    bounds = {
        "node_id": str(_NODE_ID),
        "window_start": _T0.isoformat(),
        "window_end": (_T0 + timedelta(seconds=30)).isoformat(),
        "window_sequence": 1,
    }
    return {
        "_topic": _TOPIC,
        "flow_window": {
            **bounds,
            "consumer_deltas": [
                {**bounds, "consumer_group": f"group-{index}", "topic": _TOPIC}
                for index in range(consumers)
            ],
            "produce_deltas": [
                {**bounds, "topic": _TOPIC, "messages_produced": 3}
                for _ in range(produced)
            ],
        },
    }


@pytest.mark.unit
@pytest.mark.parametrize("produced", [0, 1])
def test_a_window_with_no_consumer_deltas_is_attested_as_a_no_op(
    writer: ConsumerFlowProjectionWriter, produced: int
) -> None:
    result = writer.handle(_heartbeat(produced=produced))

    assert result["rows_upserted"] == 0
    reason = read_attested_noop_reason(result, topic=_TOPIC)
    assert reason is not None, f"the runtime would log a zero-row ERROR: {result}"
    assert reason.value == "skipped"
    statements = cast("_Adapter", writer.db).statements
    assert any("topic_produce_windows (" in s for s in statements) is bool(produced)


@pytest.mark.unit
def test_consumer_deltas_that_write_no_row_are_not_attested(
    writer: ConsumerFlowProjectionWriter,
) -> None:
    result = writer.handle(_heartbeat(consumers=1))

    assert result["rows_upserted"] == 0
    assert result["rows_refused_by_ordering_guard"] == 1
    assert read_attested_noop_reason(result, topic=_TOPIC) is None


@pytest.mark.unit
def test_a_heartbeat_with_no_window_keeps_its_own_classification(
    writer: ConsumerFlowProjectionWriter,
) -> None:
    result = writer.handle(_heartbeat(window=False))

    assert read_attested_noop_reason(result, topic=_TOPIC) is None
