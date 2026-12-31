# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real-Postgres proof that a late refusal keeps the stored row (OMN-18925).

The unit module proves the rule over recording stores. This one applies the
node's whole migration chain to a throwaway PostgreSQL 16 schema and runs both
writers against it, so the stored column types and the insert-only ``created_at``
are the real ones.

WHICH DATABASE is the caller lane module's choice: the CI service named by
``INTEGRATION_POSTGRES_PASSWORD``, else an owned localhost-only container.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.projection.postgres_sync_database import PostgresSyncProjectionAdapter
from omnimarket.projection.runner import MessageMeta
from tests import test_omn19860_caller_lane_projection_real_postgres as base
from tests.unit.projection.test_late_refusal_keeps_outcome_omn18925 import (
    ANSWERED_AT,
    REFUSED_AT,
    _answered,
    _canonical,
    _refusal,
)

postgres = base.postgres


def _for(correlation_id: str, payload: dict[str, object]) -> dict[str, Any]:
    return {**payload, "correlation_id": correlation_id, "tenant_id": "omninode"}


async def _row(admin: asyncpg.Connection, correlation_id: str) -> dict[str, Any]:
    row = await admin.fetchrow(
        "SELECT * FROM delegation_events WHERE correlation_id = $1", correlation_id
    )
    assert row is not None, f"no delegation_events row for {correlation_id}"
    return dict(row)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_runtime_writer_keeps_the_answer_and_the_first_date(
    postgres: base._Postgres,
) -> None:
    answered, refused = str(uuid4()), str(uuid4())
    meta = MessageMeta(partition=0, offset=1, fallback_id=answered)
    async with (
        base._provisioned(postgres) as (admin, schema),
        base._runner(postgres, schema) as runner,
    ):
        await runner._project_delegate_skill_terminal(_for(answered, _answered()), meta)
        before = await _row(admin, answered)
        await runner._project_delegate_skill_terminal(_for(answered, _refusal()), meta)
        assert await _row(admin, answered) == before

        await runner._project_delegate_skill_terminal(
            _for(refused, _refusal(at=ANSWERED_AT)), meta
        )
        first = await _row(admin, refused)
        await runner._project_delegate_skill_terminal(_for(refused, _refusal()), meta)
        assert (await _row(admin, refused))["created_at"] == first["created_at"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_sync_writer_keeps_the_answer_and_the_first_date(
    postgres: base._Postgres,
) -> None:
    answered, refused = str(uuid4()), str(uuid4())
    async with base._provisioned(postgres) as (admin, schema):
        adapter = PostgresSyncProjectionAdapter(postgres.dsn(schema))
        handler = HandlerProjectionDelegation(publisher=base._NullPublisher())
        try:
            handler.handle({**_for(answered, _answered()), "_db": adapter})
            before = await _row(admin, answered)
            handler.handle({**_for(answered, _refusal()), "_db": adapter})
            assert await _row(admin, answered) == before

            early = _refusal(at=ANSWERED_AT)
            handler.handle({**_for(refused, early), "_db": adapter})
            first = await _row(admin, refused)
            handler.handle({**_for(refused, _refusal()), "_db": adapter})
            assert (await _row(admin, refused))["created_at"] == first["created_at"]
        finally:
            close = getattr(adapter, "close", None)
            if callable(close):
                close()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_canonical_refusals_keep_the_answer_and_the_first_date(
    postgres: base._Postgres,
) -> None:
    """Both writers, over the canonical terminal rather than the skill one."""
    answer = _canonical(at=ANSWERED_AT, refused=False)
    early = _canonical(at=ANSWERED_AT, refused=True)
    late = _canonical(at=REFUSED_AT, refused=True)
    meta = MessageMeta(partition=0, offset=1, fallback_id="canonical")
    async with (
        base._provisioned(postgres) as (admin, schema),
        base._runner(postgres, schema) as runner,
    ):
        adapter = PostgresSyncProjectionAdapter(postgres.dsn(schema))
        handler = HandlerProjectionDelegation(publisher=base._NullPublisher())

        async def runtime_write(payload: dict[str, Any]) -> None:
            assert await runner._project_delegation_terminal_result(payload, meta)

        async def sync_write(payload: dict[str, Any]) -> None:
            handler.handle({**payload, "_db": adapter})

        try:
            for write in (runtime_write, sync_write):
                answered, refused = str(uuid4()), str(uuid4())
                await write(_for(answered, answer))
                before = await _row(admin, answered)
                await write(_for(answered, late))
                assert await _row(admin, answered) == before

                await write(_for(refused, early))
                first = await _row(admin, refused)
                await write(_for(refused, late))
                assert (await _row(admin, refused))["created_at"] == first["created_at"]
        finally:
            close = getattr(adapter, "close", None)
            if callable(close):
                close()
