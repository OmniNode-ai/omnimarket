# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The publish round asks the real topology resolver for its bindings, in every profile.

Nothing here replaces ``db_for`` or the id query. The contract's own table declarations go through the resolver that a
runtime uses. Only the database driver is a stand-in, which answers the two queries the writer sends a pool.
"""

from __future__ import annotations

import json
import types
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from importlib import resources
from typing import Any

import pytest
import yaml

from omnimarket.adapters import asyncpg_adapter
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_projection_overlay_store.handlers.handler_overlay_store_projection import (
    HandlerOverlayStoreProjectionRunner,
)
from omnimarket.nodes.node_projection_overlay_store.runtime_overlay_store_writer import (
    OverlayStoreWriterProcess,
)
from tests.unit.nodes.node_projection_overlay_store.support import (
    LOADED_AT,
    LOADED_TOPIC,
    META,
    SNAPSHOT_TOPIC,
    default_load,
)

pytestmark = pytest.mark.unit

PROFILES: tuple[str, ...] = tuple(
    yaml.safe_load(
        resources.files("omnibase_infra.topology")
        .joinpath("application_database_profiles.yaml")
        .read_text(encoding="utf-8")
    )["profiles"]
)
# An id no set may name, so it is published only if the table is asked which ids it holds.
SILENT = "a_setting_nobody_writes_again"


def _record(overlay_id: str, revision: int) -> ModelOverlayStoreRecord:
    document = {"value": overlay_id}
    return ModelOverlayStoreRecord(
        overlay_id=overlay_id,
        digest=document_digest(document),
        document=document,
        source_ref="seed@abc123",
        loaded_by="loader",
        loaded_at=LOADED_AT,
        revision=revision,
    )


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> InMemoryOverlayStore:
    """The table, reached through a driver that stands where asyncpg does."""
    held = InMemoryOverlayStore()

    class _Connection:
        async def fetch(self, query: str, *args: object) -> list[dict[str, str]]:
            assert "overlay_store" in query
            return [{"overlay_id": name} for name in sorted(held._records)]

    class _Pool:
        @asynccontextmanager
        async def acquire(self) -> AsyncIterator[_Connection]:
            yield _Connection()

    class _Driver:
        def __init__(self, dsn: str | None = None, **_: object) -> None:
            self.pool = _Pool()

        async def connect(self) -> None:
            return None

        async def close(self) -> None:
            return None

        async def fetchval(self, query: str, *args: object) -> str:
            return "omninode_runtime"

    monkeypatch.setattr(asyncpg_adapter, "AsyncpgAdapter", _Driver)
    monkeypatch.setenv(
        "OMNINODE_INTERNAL_DB_URL", "postgresql://omninode_runtime@db.invalid/app"
    )
    monkeypatch.delenv("ONEX_SECRET_RESOLVER_CONFIG_PATH", raising=False)
    return held


class Sent:
    def __init__(self) -> None:
        self.records: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, topic: str, key: bytes | None, value: bytes) -> None:
        self.records.append((topic, json.loads(value)))

    def snapshot_ids(self) -> list[str]:
        return [v["overlay_id"] for t, v in self.records if t == SNAPSHOT_TOPIC]


async def _topic_ids() -> Sequence[str]:
    return ()


def test_the_profiles_read_are_the_whole_catalog() -> None:
    assert len(PROFILES) > 1


@pytest.mark.parametrize("profile", PROFILES)
async def test_a_runtime_delivery_publishes_the_held_records(
    profile: str,
    table: InMemoryOverlayStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("ONEX_DATABASE_TOPOLOGY_PROFILE", profile)
    assert await table.adopt_version(_record(SILENT, 4))
    sent = Sent()
    runner = HandlerOverlayStoreProjectionRunner(
        publish_keyed_fn=sent.publish,
        store_factory=lambda _pool: table,
        mirror_store_factory=lambda: None,
        topic_ids_fn=_topic_ids,
    )
    try:
        assert await runner.project_runtime_event(
            LOADED_TOPIC, dict(default_load()), META
        )
    finally:
        await runner.close_runtime_resources()
    assert "renewal failed" not in caplog.text
    assert SILENT in sent.snapshot_ids()


@pytest.mark.parametrize("profile", PROFILES)
async def test_the_writer_process_publishes_the_held_records_at_start(
    profile: str, table: InMemoryOverlayStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_DATABASE_TOPOLOGY_PROFILE", profile)
    assert await table.adopt_version(_record(SILENT, 4))
    sent = Sent()
    process = OverlayStoreWriterProcess(
        overlay_ids=("a_declared_id_the_table_lacks",),
        publish_keyed_fn=sent.publish,
        store_factory=lambda _pool: table,
        mirror_store_factory=lambda: types.SimpleNamespace(read_current=_nothing_held),
        topic_ids_fn=_topic_ids,
    )
    await process._connect_standalone_databases()
    assert sent.snapshot_ids() == [SILENT]


async def _nothing_held(overlay_id: str) -> None:
    return None
