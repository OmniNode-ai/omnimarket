# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection writes each committed record to the settings store the process's bootstrap inputs name (OMN-24052).

Before this, ``settings set`` was accepted and projected into the database, and nothing put the record in the store the
readers query, so ``settings get`` answered no value.
"""

from __future__ import annotations

import types
from typing import Any

import pytest
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.overlay_store.store_wiring import KIND_INPUT
from omnimarket.nodes.node_projection_overlay_store.handlers import (
    handler_overlay_store_projection as handler_module,
)
from omnimarket.nodes.node_projection_overlay_store.handlers.handler_overlay_store_projection import (
    HandlerOverlayStoreProjectionRunner,
    mirror_store_from_environment,
)
from tests.unit.nodes.node_projection_overlay_store.support import (
    LOADED_TOPIC,
    META,
    NOW,
    OVERLAY_ID,
    default_load,
    set_write,
)

pytestmark = pytest.mark.unit


def _runner(
    monkeypatch: pytest.MonkeyPatch,
    held: InMemoryOverlayStore,
    mirror: ProtocolOverlayStore | None,
) -> HandlerOverlayStoreProjectionRunner:
    monkeypatch.setattr(handler_module, "PostgresOverlayStore", lambda _pool: held)
    monkeypatch.setattr(
        HandlerOverlayStoreProjectionRunner,
        "db_for",
        lambda _self, _table, **_options: types.SimpleNamespace(pool=None),
    )

    async def publish(topic: str, key: bytes | None, value: bytes) -> None:
        return None

    return HandlerOverlayStoreProjectionRunner(
        publish_keyed_fn=publish,
        mirror_store_factory=lambda: mirror,
        clock=lambda: NOW,
    )


@pytest.mark.asyncio
async def test_a_committed_set_is_readable_from_the_settings_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held, mirror = InMemoryOverlayStore(), InMemoryOverlayStore()
    runner = _runner(monkeypatch, held, mirror)
    await runner.project_event(LOADED_TOPIC, default_load(), META)
    first = await mirror.read_current(OVERLAY_ID)
    assert first is not None
    assert first["document"]["owner"] == "owner-a"
    assert first["heartbeat_at"] == "2026-11-24T12:00:00+00:00"
    await runner.project_event(LOADED_TOPIC, set_write(based_on_revision=1), META)
    current = await mirror.read_current(OVERLAY_ID)
    assert current is not None
    assert current["document"]["owner"] == "owner-b"
    assert current["revision"] == 2


@pytest.mark.asyncio
async def test_a_conflicting_set_writes_nothing_to_the_settings_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held, mirror = InMemoryOverlayStore(), InMemoryOverlayStore()
    runner = _runner(monkeypatch, held, mirror)
    await runner.project_event(LOADED_TOPIC, default_load(), META)
    await runner.project_event(LOADED_TOPIC, set_write(based_on_revision=1), META)
    before = await mirror.read_current(OVERLAY_ID)
    stale: dict[str, Any] = set_write(
        write_id="w-stale", based_on_revision=1, value="x"
    )
    await runner.project_event(LOADED_TOPIC, stale, META)
    assert await mirror.read_current(OVERLAY_ID) == before


@pytest.mark.asyncio
async def test_no_settings_store_named_leaves_the_projection_as_it_was(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = InMemoryOverlayStore()
    runner = _runner(monkeypatch, held, None)
    assert await runner.project_event(LOADED_TOPIC, default_load(), META)
    assert await held.read_current(OVERLAY_ID) is not None


@pytest.mark.asyncio
async def test_a_settings_store_that_refuses_the_write_fails_the_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Down:
        async def write_version(self, record: Any) -> bool:
            raise ConnectionError("the settings store is down")

        async def read_current(self, overlay_id: str) -> None:
            return None

    runner = _runner(monkeypatch, InMemoryOverlayStore(), Down())
    with pytest.raises(ConnectionError):
        await runner.project_event(LOADED_TOPIC, default_load(), META)


def test_environment_without_a_kind_names_no_store() -> None:
    assert mirror_store_from_environment({}) is None


def test_environment_with_a_kind_builds_the_store_it_names() -> None:
    built = mirror_store_from_environment(
        {
            KIND_INPUT: "store_in_memory",
        },
        backends={"store_in_memory": _MemoryBackend()},
    )
    assert isinstance(built, InMemoryOverlayStore)


class _MemoryBackend:
    spec = types.SimpleNamespace(kind="store_in_memory", inputs=(), secrets=())

    def build(self, inputs: Any, secrets: Any) -> InMemoryOverlayStore:
        return InMemoryOverlayStore()
