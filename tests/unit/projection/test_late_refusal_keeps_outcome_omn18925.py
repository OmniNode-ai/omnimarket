# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: a late refusal that ran nothing keeps the stored outcome and date.

A command can be handled a second time days after its run ended, and be refused
because its queue wait has spent its time. That refusal calls no model, so a run
answered on 26 December and refused on 29 December keeps its answer and its date.
Both writers are exercised: the sync handler and the runtime runner.
"""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    TABLE,
    HandlerProjectionDelegation,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.projection.runner import MessageMeta
from tests.helpers.tenant_registry import PROJECTION_TENANT_UUID, seed_tenant_registry

CORRELATION_ID = "c4f2a1de-0000-4d15-8925-000000000057"
MODEL_NAME = "stub-coder-model"
ANSWERED_AT = "2026-12-26T18:33:00+00:00"
REFUSED_AT = "2026-12-29T17:55:00+00:00"
ANSWER = "the stored answer"
FAILED_TOPIC = "onex.evt.omnimarket.delegate-skill-failed.v1"


def _skill_terminal(
    *,
    at: str,
    cause: str | None = None,
    attempted: bool = True,
    model: str = MODEL_NAME,
) -> dict[str, object]:
    attempt = {
        "tier": "local",
        "backend_id": "local",
        "model_id": MODEL_NAME,
        "quality_gate_passed": cause is None,
        "cost_usd": 0.0,
        "failure_class": None if cause is None else "provider_error",
    }
    payload: dict[str, object] = {
        "_event_type": FAILED_TOPIC
        if cause
        else "onex.evt.omnimarket.delegate-skill-completed.v1",
        "tenant_id": str(PROJECTION_TENANT_UUID),
        "correlation_id": CORRELATION_ID,
        "task_type": "test",
        "status": "failed" if cause else "completed",
        "emitted_at": at,
        "model_name": model if attempted else "",
        "response": "" if cause else ANSWER,
        "quality_gate_passed": cause is None,
        "metrics": {"input_tokens": 0, "output_tokens": 0, "latency_ms": 0},
        "attempts": [attempt] if attempted else [],
    }
    if cause:
        payload["terminal_failure_cause"] = cause
        payload["error_message"] = f"{cause} at {at}"
    return payload


def _answered(at: str = ANSWERED_AT) -> dict[str, object]:
    return _skill_terminal(at=at)


def _refusal(
    at: str = REFUSED_AT, cause: str = "refused_before_dispatch"
) -> dict[str, object]:
    payload = _skill_terminal(at=at, cause=cause, attempted=False)
    payload["error_message"] = "queue_budget_exhausted: no rung was run"
    payload["queue_wait_ms"] = 258_000_000
    return payload


def _canonical(*, at: str, refused: bool) -> dict[str, object]:
    payload: dict[str, object] = {
        "_event_type": "onex.evt.omnimarket.delegation-failed.v1"
        if refused
        else "onex.evt.omnimarket.delegation-completed.v1",
        "tenant_id": str(PROJECTION_TENANT_UUID),
        "correlation_id": CORRELATION_ID,
        "task_type": "test",
        "model_used": "" if refused else MODEL_NAME,
        "content": "" if refused else ANSWER,
        "quality_passed": not refused,
        "latency_ms": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "timestamp": at,
    }
    if refused:
        payload["terminal_failure_cause"] = "refused_before_dispatch"
        payload["terminal_ok"] = False
    return payload


def _replay(*events: dict[str, object]) -> list[dict[str, Any]]:
    """The row after each event, written by the sync handler."""
    db = InmemoryDatabaseAdapter()
    seed_tenant_registry(db)
    handler = HandlerProjectionDelegation()
    rows: list[dict[str, Any]] = []
    for event in events:
        handler.handle({**event, "_db": db})
        (row,) = db.query(TABLE, {"correlation_id": CORRELATION_ID})
        rows.append(dict(row))
    return rows


@pytest.mark.unit
def test_late_refusal_keeps_the_answer_and_its_date() -> None:
    answered, after = _replay(_answered(), _refusal())
    assert answered["response_text"] == ANSWER
    assert str(answered["created_at"]).startswith("2026-12-26")
    assert after == answered


@pytest.mark.unit
def test_late_refusal_keeps_a_stored_failure_of_a_run() -> None:
    failed, after = _replay(
        _skill_terminal(at=ANSWERED_AT, cause="provider_error"), _refusal()
    )
    assert failed["terminal_failure_cause"] == "provider_error"
    assert after == failed


@pytest.mark.unit
def test_late_hand_back_with_no_attempt_keeps_the_answer() -> None:
    answered, after = _replay(_answered(), _refusal(cause="returned_to_caller"))
    assert after == answered


@pytest.mark.unit
def test_late_canonical_refusal_keeps_the_answer() -> None:
    answered, after = _replay(_answered(), _canonical(at=REFUSED_AT, refused=True))
    assert after == answered


@pytest.mark.unit
def test_a_hand_back_after_an_attempt_is_still_written() -> None:
    """The attempt record alone shows it ran, even when no model is named."""
    event = _skill_terminal(at=REFUSED_AT, cause="returned_to_caller", model="")
    (attempt,) = cast(list[dict[str, object]], event["attempts"])
    attempt["model_id"] = ""
    _, after = _replay(_answered(), event)
    assert after["terminal_failure_cause"] == "returned_to_caller"


@pytest.mark.unit
def test_another_cause_with_no_attempt_is_not_a_refusal() -> None:
    event = _skill_terminal(at=REFUSED_AT, cause="provider_error", attempted=False)
    _, after = _replay(_answered(), event)
    assert after["terminal_failure_cause"] == "provider_error"


@pytest.mark.unit
def test_a_hand_back_that_names_its_model_is_still_written() -> None:
    """A single-rung canonical terminal carries no ladder and still ran."""
    event = _canonical(at=REFUSED_AT, refused=True)
    event["terminal_failure_cause"] = "returned_to_caller"
    event["model_used"] = MODEL_NAME
    _, after = _replay(_answered(), event)
    assert after["terminal_failure_cause"] == "returned_to_caller"


@pytest.mark.unit
def test_a_late_failure_of_a_run_is_still_written() -> None:
    _, after = _replay(
        _answered(), _skill_terminal(at=REFUSED_AT, cause="provider_error")
    )
    assert after["terminal_failure_cause"] == "provider_error"


@pytest.mark.unit
def test_a_first_refusal_is_written() -> None:
    (row,) = _replay(_refusal())
    assert row["terminal_failure_cause"] == "refused_before_dispatch"
    assert str(row["created_at"]).startswith("2026-12-29")


@pytest.mark.unit
def test_a_second_refusal_keeps_the_first_date() -> None:
    first, after = _replay(_refusal(at=ANSWERED_AT), _refusal())
    assert after["queue_wait_ms"] == 258_000_000
    assert after["timestamp"] != first["timestamp"]
    assert after["created_at"] == first["created_at"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "late",
    [_refusal(), _canonical(at=REFUSED_AT, refused=True)],
    ids=["skill_refusal", "canonical_refusal"],
)
def test_a_skipped_refusal_reports_no_row_written(late: dict[str, object]) -> None:
    db = InmemoryDatabaseAdapter()
    seed_tenant_registry(db)
    handler = HandlerProjectionDelegation()
    assert handler.handle({**_answered(), "_db": db})["rows_upserted"] == 1
    assert handler.handle({**late, "_db": db})["rows_upserted"] == 0


def _runner(
    stored: list[dict[str, Any]],
) -> tuple[DelegationProjectionRunner, list[str]]:
    """A runtime runner over a store that answers reads and records statements."""
    statements: list[str] = []

    async def execute(query: str, *args: object, **kwargs: object) -> list[Any]:
        statements.append(query)
        if query.startswith("SELECT * FROM delegation_events"):
            return stored
        return []

    db = MagicMock(spec=AsyncpgAdapter)
    db.execute = AsyncMock(side_effect=execute)
    runner = DelegationProjectionRunner()
    runner._db = db
    vars(runner).update(
        _resolve_write_tenant_uuid=AsyncMock(return_value=str(PROJECTION_TENANT_UUID)),
        _publish_row_snapshot=AsyncMock(),
        _materialize_budget_state_async=AsyncMock(),
    )
    return runner, statements


def _row_writes(statements: list[str]) -> list[str]:
    return [s for s in statements if s.startswith("INSERT INTO delegation_events")]


_STORED_ANSWER: dict[str, Any] = {
    "correlation_id": CORRELATION_ID,
    "tenant_id": str(PROJECTION_TENANT_UUID),
    "terminal_ok": True,
    "model_name": MODEL_NAME,
    "response_text": ANSWER,
}
_META = MessageMeta(topic=FAILED_TOPIC, partition=0, offset=1, fallback_id="f")


@pytest.mark.unit
async def test_runtime_skill_refusal_writes_nothing_over_an_answer() -> None:
    runner, statements = _runner([_STORED_ANSWER])
    assert await runner._project_delegate_skill_terminal(_refusal(), _META)
    assert _row_writes(statements) == []


@pytest.mark.unit
async def test_runtime_canonical_refusal_writes_nothing_over_an_answer() -> None:
    runner, statements = _runner([_STORED_ANSWER])
    event = _canonical(at=REFUSED_AT, refused=True)
    assert await runner._project_delegation_terminal_result(event, _META)
    assert _row_writes(statements) == []
    cast(AsyncMock, runner._materialize_budget_state_async).assert_not_awaited()


@pytest.mark.unit
async def test_runtime_refusal_never_updates_created_at() -> None:
    runner, statements = _runner([])
    assert await runner._project_delegate_skill_terminal(_refusal(), _META)
    (statement,) = _row_writes(statements)
    insert, update = statement.split("ON CONFLICT", 1)
    assert "created_at" in insert
    assert "created_at = " not in update


@pytest.mark.unit
async def test_runtime_answer_still_updates_created_at() -> None:
    """Only a refusal that ran nothing holds the date; other writes are as before."""
    runner, statements = _runner([])
    assert await runner._project_delegate_skill_terminal(_answered(), _META)
    (statement,) = _row_writes(statements)
    assert "created_at = " in statement.split("ON CONFLICT", 1)[1]
