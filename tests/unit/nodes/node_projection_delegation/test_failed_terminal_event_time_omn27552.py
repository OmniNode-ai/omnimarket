# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed delegate-skill terminal is stamped with its envelope event time.

THE DEFECT (OMN-27552): the failed terminal payload carries no timestamp field.
``from_payload`` read the envelope time only from a whole ``_envelope`` mapping,
but the runtime-kernel pod injects it as ``_envelope_timestamp`` (OMN-18326), so
the row fell back to the projection's wall clock. A terminal drained days late
therefore read as a fresh refusal. Neither a payload time nor an envelope time
means the event is un-timed: it goes to the contract DLQ and writes no row.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.projection.runner import MessageMeta
from tests.helpers.tenant_registry import (
    PROJECTION_TENANT_SLUG,
    mock_tenant_registry,
)

pytestmark = pytest.mark.unit

_ENVELOPE_TIME = datetime(2026, 12, 12, 0, 6, 44, tzinfo=UTC)


def _failed_terminal() -> dict[str, Any]:
    # Derived from the producer's response model; it names no time field.
    wire = ModelDelegateSkillResponse(
        status="failed",
        correlation_id=str(uuid4()),
        task_type="document",
        error_message="queue_budget_exhausted",
    ).model_dump(mode="json", exclude_none=True)
    return {**wire, "tenant_id": PROJECTION_TENANT_SLUG}


def _run(payload: dict[str, Any]) -> tuple[AsyncMock, AsyncMock]:
    runner = DelegationProjectionRunner()
    db = AsyncMock()
    db.execute = AsyncMock(return_value=[])
    mock_tenant_registry(db)
    runner._db = cast("Any", db)
    dlq = AsyncMock(return_value=True)
    runner._route_malformed_to_dlq = dlq  # type: ignore[method-assign]
    topic = runner._topic_delegate_skill_failed
    meta = MessageMeta(partition=0, offset=1, fallback_id=payload["correlation_id"])
    assert asyncio.run(runner.project_event(topic, payload, meta)) is True
    return db, dlq


def _insert_timestamp(db: AsyncMock) -> object:
    inserts = [
        c
        for c in db.execute.await_args_list
        if str(c.args[0]).strip().startswith("INSERT INTO delegation_events")
    ]
    assert len(inserts) == 1
    sql = str(inserts[0].args[0])
    columns = [c.strip() for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
    slots = [s.strip() for s in sql.split("VALUES (", 1)[1].split(")", 1)[0].split(",")]
    bound = [c for c, s in zip(columns, slots, strict=True) if s.startswith("$")]
    return dict(zip(bound, inserts[0].args[1:], strict=True))["timestamp"]


def test_envelope_timestamp_kernel_injected_stamps_the_row() -> None:
    payload = _failed_terminal() | {"_envelope_timestamp": _ENVELOPE_TIME.isoformat()}
    db, dlq = _run(payload)
    assert _insert_timestamp(db) == _ENVELOPE_TIME
    dlq.assert_not_awaited()


def test_envelope_timestamp_runner_seam_stamps_the_row() -> None:
    payload = _failed_terminal() | {
        "_envelope": {"envelope_timestamp": _ENVELOPE_TIME.isoformat()}
    }
    db, _ = _run(payload)
    assert _insert_timestamp(db) == _ENVELOPE_TIME


def test_envelope_timestamp_never_overrides_payload_timestamp() -> None:
    own = datetime(2026, 12, 11, 23, 0, 0, tzinfo=UTC)
    payload = _failed_terminal() | {
        "timestamp": own.isoformat(),
        "_envelope_timestamp": _ENVELOPE_TIME.isoformat(),
    }
    db, _ = _run(payload)
    assert _insert_timestamp(db) == own


def test_no_event_time_goes_to_dlq_and_writes_no_row() -> None:
    db, dlq = _run(_failed_terminal())
    dlq.assert_awaited_once()
    assert "no authoritative event time" in dlq.await_args.args[1]
    assert not [
        c
        for c in db.execute.await_args_list
        if str(c.args[0]).strip().startswith("INSERT INTO delegation_events")
    ]
