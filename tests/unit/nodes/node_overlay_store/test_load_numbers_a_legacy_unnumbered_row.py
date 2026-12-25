# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A settings row stored before revisions existed is numbered by the next load (OMN-27590).

A row saved before revisions existed stays at revision 0, because the load numbered a row only when its digest
changed, and ``ModelOverlaySettingsRecord`` refuses a revision below 1. An unchanged load now gives such a row
revision 1; a row that already has a revision keeps it.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.store_postgres import PostgresOverlayStore
from omnimarket.models.overlay_store import ModelOverlayStoreWrite, document_digest

pytestmark = pytest.mark.unit

OVERLAY = "legacy_row"
T0 = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
DOCUMENT: dict[str, Any] = {"schema_version": "legacy_row.v1", "setting": "value"}


class _Connection:
    def __init__(self, stored_revision: int) -> None:
        self.stored_revision = stored_revision
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, sql: str, *args: Any) -> None:
        self.executed.append((sql, args))

    async def fetchval(self, sql: str, *args: Any) -> Any:
        if "max(last_loaded_at)" in sql:
            return T0
        if "revision FROM" in sql:
            return self.stored_revision
        return None

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        return {
            "digest": document_digest(DOCUMENT),
            "document": json.dumps(DOCUMENT),
            "operator_paths": json.dumps([]),
        }

    @asynccontextmanager
    async def transaction(self) -> Any:
        yield


class _Pool:
    def __init__(self, connection: _Connection) -> None:
        self._connection = connection

    @asynccontextmanager
    async def acquire(self) -> Any:
        yield self._connection


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored", "expected"), [(0, 1), (3, 3)])
async def test_load_numbers_a_legacy_unnumbered_row(stored: int, expected: int) -> None:
    connection = _Connection(stored)
    store = PostgresOverlayStore(_Pool(connection))
    reply = await store.apply_write(
        ModelOverlayStoreWrite(
            overlay_id=OVERLAY,
            digest=document_digest(DOCUMENT),
            document=DOCUMENT,
            source_ref="legacy_row@0",
            loaded_by="overlay-store-load",
            loaded_at=T0 + timedelta(hours=1),
        )
    )
    assert reply.revision == expected
    upserts = [a for sql, a in connection.executed if "overlay_store_revision" in sql]
    assert upserts == [(OVERLAY, expected)]
