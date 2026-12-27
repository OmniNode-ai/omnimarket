# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real Postgres proof of the lab reading write path: parameter types, the conflict key and the read back."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import asyncpg
import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.nodes.node_projection_criterion_reading.handlers import (
    handler_criterion_reading_writer,
)
from omnimarket.projection.runner import MessageMeta

pytestmark = pytest.mark.integration

_SCHEMA = "omn28328_criterion_reading_write_path_test"
_MIGRATIONS = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_projection_criterion_reading/migrations"
)
_EVENT: dict[str, Any] = {
    "correlation_id": "0f8fad5b-d9cb-469f-a165-70867728950e",
    "reading": {
        "ticket_id": "OMN-1",
        "label": "AC4",
        "criterion_hash": "a" * 64,
        "verdict": "not_met",
        "revisions": [{"repository": "omnimarket", "commit": "b" * 40}],
        "command": "onex run-node node_x",
        "expected": {"comparison": "contains", "value": "ok"},
        "read_at": "2026-12-26T12:00:00+00:00",
        "reader_lane": "q-second-worker",
        "reader_run": "run-1",
        "reader_started_at": "2026-12-26T10:00:00+00:00",
    },
}


def _dsn_or_skip() -> str:
    secret = os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    )
    if not secret:
        pytest.skip("no Postgres credential is set for the write-path proof")
    host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
    port = int(os.environ.get("INTEGRATION_POSTGRES_PORT", "5432"))
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    return (
        "postgresql://"
        + quote_plus(user)
        + ":"
        + quote_plus(secret)
        + f"@{host}:{port}/{db}"
    )


@pytest.fixture
async def dsn() -> AsyncIterator[str]:
    url = _dsn_or_skip()
    conn = await asyncpg.connect(url)
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        for name in (
            "0000_create_criterion_readings.sql",
            "0001_add_control_and_contradiction.sql",
        ):
            body = (_MIGRATIONS / name).read_text()
            # The grants name the runtime role, which a throwaway database does not have.
            body = body.split("-- The writer inserts and reads back")[0]
            await conn.execute(body.replace("omninode_internal", _SCHEMA))
        yield url
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.close()


@pytest.mark.integration
async def test_a_redelivery_keeps_one_row_and_publishes_it_again(
    dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = handler_criterion_reading_writer
    for name in ("_INSERT", "_SELECT"):
        monkeypatch.setattr(
            module, name, getattr(module, name).replace("omninode_internal", _SCHEMA)
        )
    sent: list[dict[str, Any]] = []

    adapter = AsyncpgAdapter(dsn=dsn)

    class _Writer(module.CriterionReadingProjectionWriter):
        @property
        def db(self) -> Any:
            return adapter

        async def publish_snapshot_delta(self, exposure: Any, **kw: Any) -> bool:
            sent.append(kw["row"])
            return True

    writer = _Writer()
    meta = MessageMeta(partition=0, offset=0, fallback_id="0", topic="t")
    for _ in range(2):
        await writer.project_event("t", dict(_EVENT), meta)
        await adapter.connect()
        rows = await adapter.execute(
            f"SELECT COUNT(*) AS n FROM {_SCHEMA}.criterion_readings"
        )
        assert rows[0]["n"] == 1
        await adapter.close()
    assert len(sent) == 2
    assert sent[0] == sent[1]


@pytest.mark.integration
async def test_contradiction_stays_visible_on_typed_values(
    dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = handler_criterion_reading_writer
    for name in ("_INSERT", "_SELECT"):
        monkeypatch.setattr(
            module, name, getattr(module, name).replace("omninode_internal", _SCHEMA)
        )
    sent: list[dict[str, Any]] = []
    adapter = AsyncpgAdapter(dsn=dsn)

    class _Writer(module.CriterionReadingProjectionWriter):
        @property
        def db(self) -> Any:
            return adapter

        async def publish_snapshot_delta(self, exposure: Any, **kw: Any) -> bool:
            sent.append(kw["row"])
            return True

    writer = _Writer()
    meta = MessageMeta(partition=0, offset=0, fallback_id="0", topic="t")

    async def deliver(**over: Any) -> dict[str, Any]:
        event = {**_EVENT, "reading": {**_EVENT["reading"], **over}}
        result = await writer._project(event, meta)
        return {**result, **sent[-1]}

    first = await deliver()
    assert first["rows_upserted"] == 1
    # The same instant written another way, and the same object keys in another order, are the same values.
    again = await deliver(
        read_at="2026-12-26T13:00:00+01:00",
        expected={"value": "ok", "comparison": "contains"},
    )
    assert again["rows_upserted"] == 0
    assert again["contradicted_by"] is None
    other = await deliver(verdict="could_not_read")
    assert other["rows_upserted"] == 1
    assert other["verdict"] == "not_met"
    assert other["projected_at"] == first["projected_at"]
    assert "could_not_read" in other["contradicted_by"]
    old_again = await deliver()
    assert old_again["contradicted_by"] == other["contradicted_by"]
    third = await deliver(verdict="not_met", reader_run="run-9")
    assert third["rows_upserted"] == 0
    assert third["contradicted_by"] == other["contradicted_by"]
    assert old_again["control_command"] is None
    assert old_again["control_kept"] is False
