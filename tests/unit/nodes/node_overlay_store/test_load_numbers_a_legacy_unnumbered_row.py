# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A load over a row stored before revisions existed numbers it, so the settings store mirror accepts it.

Measured on dev 2026-12-14: ``node_gateway_workflow_terminal_effect`` was loaded at 19:34:50Z into a table that held its
row at revision 0 (stored before revisions existed, and no revision row numbered it). The digest was unchanged, so the
load kept revision 0, and the mirror's record model (revision at least 1) refused it on every delivery. The runtime read
no record of the overlay and refused each delegation-completed event with NodeOverlayNotFoundError.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.handlers.overlay_store.store_postgres import PostgresOverlayStore
from omnimarket.models.overlay_store import (
    ModelOverlayStoreWrite,
    document_digest,
)
from omnimarket.models.overlay_store.model_overlay_settings_record import (
    ModelOverlaySettingsRecord,
)

pytestmark = pytest.mark.unit

OVERLAY = "node_gateway_workflow_terminal_effect"
T0 = datetime(2026, 12, 14, 19, 3, 26, tzinfo=UTC)
DOCUMENT: dict[str, JsonValue] = {"publish_timeout_seconds": 5.0}


class _Connection:
    """One overlay's held row at revision 0 and every statement the store runs."""

    def __init__(self, held_revision: int) -> None:
        self.held_revision = held_revision
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, sql: str, *args: Any) -> None:
        self.executed.append((sql, args))

    async def fetchval(self, sql: str, *args: Any) -> Any:
        if "max(last_loaded_at)" in sql:
            return T0
        if "overlay_store_revision" in sql:
            return self.held_revision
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


def _load(at: datetime) -> ModelOverlayStoreWrite:
    return ModelOverlayStoreWrite(
        overlay_id=OVERLAY,
        digest=document_digest(DOCUMENT),
        document=DOCUMENT,
        source_ref=f"{OVERLAY}@237d6956",
        loaded_by="overlay-store-load",
        loaded_at=at,
    )


@pytest.mark.asyncio
async def test_a_load_over_an_unnumbered_row_with_the_same_digest_numbers_it() -> None:
    connection = _Connection(held_revision=0)
    store = PostgresOverlayStore(_Pool(connection))

    reply = await store.apply_write(_load(T0 + timedelta(minutes=31)))

    assert reply.revision == 1
    record = ModelOverlaySettingsRecord.model_validate(
        {"overlay_id": OVERLAY, "revision": reply.revision, "document": DOCUMENT}
    )
    assert record.revision == 1


@pytest.mark.asyncio
async def test_a_load_over_a_numbered_row_with_the_same_digest_keeps_its_revision() -> (
    None
):
    connection = _Connection(held_revision=3)
    store = PostgresOverlayStore(_Pool(connection))

    reply = await store.apply_write(_load(T0 + timedelta(minutes=31)))

    assert reply.revision == 3
