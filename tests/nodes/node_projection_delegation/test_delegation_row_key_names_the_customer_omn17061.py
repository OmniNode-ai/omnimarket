# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28615: a delegation row and its key are the pair of tenant and run number.

Two tenants send a terminal with the same correlation_id. Each must keep its own
row, on real Postgres with this node's full migration set, through the real
``project_event()``, for a login the row rule binds and for one it does not.

The database is the ``INTEGRATION_POSTGRES_*`` one when its password is set, and
otherwise a disposable native cluster. A host with neither FAILS rather than
skips: a skipped proof exits 0 although it proved nothing.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.events.delegation_judge_verdict import (
    EnumDelegationJudgeVerdict,
    build_delegation_judge_verdict_event,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    stored_tenant_run,
)
from omnimarket.projection.envelope import unwrap_envelope
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.snapshot_publisher import encode_snapshot_delta
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.test_omn20162_backend_id_and_host_real_postgres import (
    _runner,
    dsn,
    local_postgres,
)
from tests.unit.projection.test_delegation_backend_id_and_host_omn20162 import (
    _skill_terminal,
)

__all__ = ["dsn", "local_postgres"]

_TENANT_A = "91c74442-1233-4c97-b191-911a10346fdf"
_TENANT_B = "79afa726-3852-464f-b7a4-d4b8b9c75ee7"
# The two tenants' wire identities; the writer maps each slug to its UUID.
_SLUG_A = "beta-business-proof"
_SLUG_B = "beta-gateway-canary-79afa7263852"
_SELECT = (
    "SELECT tenant_id::text AS tenant_id, response_text FROM delegation_events "
    "WHERE correlation_id = $1 ORDER BY response_text"
)


def _terminal(tenant: str, correlation_id: str, response: str) -> dict[str, Any]:
    payload = _skill_terminal([])
    payload.update(tenant_id=tenant, correlation_id=correlation_id, response=response)
    return payload


def _meta(offset: int, correlation_id: str) -> MessageMeta:
    return MessageMeta(partition=0, offset=offset, fallback_id=correlation_id)


@asynccontextmanager
async def _bound_login(
    runner: DelegationProjectionRunner,
    admin: asyncpg.Connection,
    schema: str,
    dsn_url: str | None,
) -> AsyncIterator[None]:
    """Make the runner write as a role that row-level security binds."""
    role = f"omn28615_writer_{uuid4().hex[:12]}"
    await admin.execute(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS")
    await admin.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
    await admin.execute(f"GRANT ALL ON ALL TABLES IN SCHEMA {schema} TO {role}")
    await admin.execute(f"GRANT ALL ON ALL SEQUENCES IN SCHEMA {schema} TO {role}")
    adapter: Any = runner.db
    superuser_pool = adapter._pool
    bound = await asyncpg.create_pool(
        dsn_url or superuser_pool._connect_args[0],
        min_size=1,
        max_size=3,
        server_settings={"search_path": f"{schema},public", "role": role},
    )
    adapter._pool = bound
    try:
        yield
    finally:
        adapter._pool = superuser_pool
        await bound.close()
        await admin.execute(f"DROP OWNED BY {role}")
        await admin.execute(f"DROP ROLE {role}")


@pytest.mark.integration
@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
async def test_two_tenants_with_one_run_number_keep_two_rows(
    dsn: str | None, bound: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid = str(uuid4())
    published: list[tuple[Any, dict[str, Any]]] = []

    async with _runner(dsn) as (runner, admin, schema):
        real_publish = runner.publish_snapshot_delta

        async def record(exposure: Any, **kwargs: Any) -> bool:
            if exposure.table == "delegation_events":
                published.append((exposure, kwargs["row"]))
            return await real_publish(exposure, **kwargs)

        monkeypatch.setattr(runner, "publish_snapshot_delta", record)
        login = _bound_login(runner, admin, schema, dsn) if bound else _no_change()
        async with login:
            topic = runner._topic_delegate_skill_completed
            for offset, (tenant, text) in enumerate(
                [(_SLUG_A, "a-first"), (_SLUG_B, "b-first"), (_SLUG_A, "a-again")]
            ):
                assert await runner.project_event(
                    topic, _terminal(tenant, cid, text), _meta(offset, cid)
                )
            stored = await stored_tenant_run(
                runner.db, "delegation_events", cid, _TENANT_B
            )
            assert [r["response_text"] for r in stored] == ["b-first"]
        rows = [dict(r) for r in await admin.fetch(_SELECT, cid)]

    assert rows == [
        {"tenant_id": _TENANT_A, "response_text": "a-again"},
        {"tenant_id": _TENANT_B, "response_text": "b-first"},
    ]
    keys: dict[str, set[bytes]] = {}
    for exposure, row in published:
        message = encode_snapshot_delta(
            exposure,
            op="upsert",
            row=row,
            source_event_id=cid,
            source_topic="t",
            source_partition=0,
            source_offset=0,
            observed_at="2026-01-01T00:00:00+00:00",
        )
        assert message is not None
        keys.setdefault(exposure.topic, set()).add(message.key)
    assert keys, "no per-row snapshot was published"
    assert all(len(found) == 2 for found in keys.values()), keys


@asynccontextmanager
async def _no_change() -> AsyncIterator[None]:
    yield


def test_the_local_store_takes_the_pair_as_its_conflict_target(tmp_path: Any) -> None:
    store = SqliteDatabaseAdapter(tmp_path / "evidence.db")
    key = "tenant_id,correlation_id"
    row: dict[str, object] = {
        "tenant_id": _TENANT_A,
        "correlation_id": str(uuid4()),
        "task_type": "test",
        "delegated_to": "local",
        "response_text": "first",
    }
    assert store.upsert("delegation_events", key, row)
    assert store.upsert("delegation_events", key, {**row, "response_text": "again"})
    stored = store.query("delegation_events", {"correlation_id": row["correlation_id"]})
    assert [r["response_text"] for r in stored] == ["again"]


def _delivery(tenant: str, payload: dict[str, Any]) -> dict[str, Any]:
    """One event as the runner receives it: the payload plus its envelope."""
    record = {
        "payload": payload,
        "envelope_id": str(uuid4()),
        "correlation_id": payload["correlation_id"],
        "envelope_timestamp": datetime.now(UTC).isoformat(),
        "tenant_id": tenant,
    }
    unwrapped = unwrap_envelope(json.dumps(record).encode("utf-8"))
    assert unwrapped is not None
    return unwrapped


@pytest.mark.integration
@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
async def test_a_rung_verdict_is_judged_against_its_own_tenants_row(
    dsn: str | None, bound: bool
) -> None:
    """A tenant with no stored run gets no row from another tenant's run."""
    cid = str(uuid4())
    verdict = {
        "correlation_id": cid,
        "passed": True,
        "fail_category": "pass",
        "quality_score": 1.0,
        "failure_reasons": [],
        "fallback_recommended": False,
        "score_source": "deterministic_acceptance",
        "actual_score": 1.0,
    }

    async with _runner(dsn) as (runner, admin, schema):
        login = _bound_login(runner, admin, schema, dsn) if bound else _no_change()
        async with login:
            assert await runner.project_event(
                runner._topic_delegate_skill_completed,
                _terminal(_SLUG_A, cid, "a-first"),
                _meta(0, cid),
            )
            # Blank, so a verdict that reads this row has a column to fill.
            await admin.execute(
                "UPDATE delegation_events SET score_source = NULL "
                "WHERE correlation_id = $1",
                cid,
            )
            topic = runner._topic_quality_gate_result
            assert topic
            assert await runner.project_event(
                topic, _delivery(_SLUG_B, verdict), _meta(1, cid)
            )
        rows = await admin.fetch(
            "SELECT tenant_id::text AS tenant_id, score_source "
            "FROM delegation_events WHERE correlation_id = $1",
            cid,
        )

    assert [dict(r) for r in rows] == [{"tenant_id": _TENANT_A, "score_source": None}]


@pytest.mark.integration
@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound"])
@pytest.mark.parametrize(
    "sender_has_a_run", [True, False], ids=["sender-stored", "sender-absent"]
)
async def test_a_judge_verdict_is_filed_under_its_sender_only(
    dsn: str | None,
    bound: bool,
    sender_has_a_run: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cid = uuid4()
    refused: list[str] = []
    event = build_delegation_judge_verdict_event(
        correlation_id=cid,
        task_type="research",
        judge_model="judge-model",
        judge_model_version="v1",
        judge_provider="zai",
        rubric_id="rubric-1",
        rubric_hash="sha256:" + "a" * 64,
        prompt="prompt text",
        judged_input="input text",
        temperature=0.0,
        judge_node_version="1.0.0",
        reasoning="reasoning text",
        verdict=EnumDelegationJudgeVerdict.PASS,
        actual_score=0.9,
    )

    async with _runner(dsn) as (runner, admin, schema):

        async def record(data: Any, reason: str, meta: Any = None) -> bool:
            refused.append(reason)
            return True

        monkeypatch.setattr(runner, "_route_malformed_to_dlq", record)
        login = _bound_login(runner, admin, schema, dsn) if bound else _no_change()
        async with login:
            senders = [_SLUG_A, _SLUG_B] if sender_has_a_run else [_SLUG_A]
            for offset, tenant in enumerate(senders):
                assert await runner.project_event(
                    runner._topic_delegate_skill_completed,
                    _terminal(tenant, str(cid), "answer"),
                    _meta(offset, str(cid)),
                )
            assert await runner.project_event(
                runner._topic_judge_verdict,
                _delivery(_SLUG_B, event.model_dump(mode="json")),
                _meta(2, str(cid)),
            )
        filed = await admin.fetch(
            "SELECT tenant_id::text AS tenant_id "
            "FROM delegation_judge_verdict_events WHERE correlation_id = $1",
            str(cid),
        )

    expected = [_TENANT_B] if sender_has_a_run else []
    assert [r["tenant_id"] for r in filed] == expected
    assert len(refused) == (0 if sender_has_a_run else 1), refused
