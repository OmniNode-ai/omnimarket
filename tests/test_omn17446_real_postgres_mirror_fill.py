# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-17446: the start-up fill writes rows a real Postgres accepts.

Runs against the DSN in ``INTEGRATION_POSTGRES_DSN``, in a disposable schema.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_projection_tenant_registry.handlers.handler_tenant_registry_projection import (
    HandlerTenantRegistryProjectionRunner as Runner,
)

pytestmark = pytest.mark.integration

_MIGRATION = (
    Path(__file__).parents[1]
    / "src/omnimarket/nodes/node_projection_tenant_registry/migrations"
    / "0000_create_tenant_registry_mirror.sql"
)


class _Topic:
    """The topic side only; the database is real."""

    def __init__(self, slugs: list[str]) -> None:
        self.records = [
            SimpleNamespace(
                partition=0,
                offset=i,
                value=json.dumps(
                    {
                        "operation": "TENANT_CREATED",
                        "payload": {
                            "tenant": {
                                "tenant_id": str(uuid.uuid5(uuid.NAMESPACE_DNS, slug)),
                                "tenant_slug": slug,
                                "status": "active",
                                "created_at": "2026-01-01T00:00:00+00:00",
                            }
                        },
                    }
                ).encode(),
            )
            for i, slug in enumerate(slugs)
        ]
        self.tp = _Partition()
        self.cursor = 0

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    def assignment(self) -> set[Any]:
        return {self.tp}

    async def seek_to_beginning(self, *partitions: Any) -> None:
        self.cursor = 0

    async def end_offsets(self, partitions: list[Any]) -> dict[Any, int]:
        return {tp: len(self.records) for tp in partitions}

    async def position(self, partition: Any) -> int:
        return self.cursor

    async def getone(self, *partitions: Any) -> Any:
        self.cursor += 1
        return self.records[self.cursor - 1]


class _Partition:
    partition = 0


async def test_the_fill_writes_lacking_tenants_to_real_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dsn = os.environ.get("INTEGRATION_POSTGRES_DSN", "")
    if not dsn:
        pytest.skip("INTEGRATION_POSTGRES_DSN is not set")

    from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter

    schema = f"omn17446_{uuid.uuid4().hex[:12]}"
    admin = AsyncpgAdapter(dsn=dsn)
    await admin.connect()
    await admin.execute(f"CREATE SCHEMA {schema}")
    separator = "&" if "?" in dsn else "?"
    scoped = f"{dsn}{separator}options=-csearch_path%3D{schema}"
    db = AsyncpgAdapter(dsn=scoped)
    try:
        await db.connect()
        import asyncpg

        migrate = await asyncpg.connect(scoped)
        try:
            await migrate.execute(_MIGRATION.read_text())
        finally:
            await migrate.close()

        async def connect(self: Runner) -> None:
            self._db = db

        async def close(self: Runner) -> None: ...

        monkeypatch.setattr(Runner, "_connect_standalone_databases", connect)
        monkeypatch.setattr(Runner, "_close_standalone_databases", close)
        monkeypatch.setattr(
            Runner, "build_earliest_reader", lambda *_: _Topic(["one", "two"])
        )

        assert await Runner().fill_mirror_from_topic() == (2, [])
        assert await Runner().fill_mirror_from_topic() == (0, [])
    finally:
        await db.close()
        await admin.execute(f"DROP SCHEMA {schema} CASCADE")
        await admin.close()
