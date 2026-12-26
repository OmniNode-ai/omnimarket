# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The running door takes changed bounds from the settings store: no restart, no waiting request, no bound it cannot honour."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.store_valkey import ValkeyOverlayStore
from omnimarket.nodes.node_gateway_batch_ingest_effect import overlay as door_overlay
from omnimarket.nodes.node_gateway_batch_ingest_effect.asgi import (
    BatchIngestApp,
    OverlayBindings,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.claims_jwks import LabJwksClaims
from tests.nodes.node_gateway_batch_ingest_effect.fakes import (
    MOUNT_CEILING,
    PREFIX,
    FakePublisher,
    batch,
    make_overlay,
    overlay_document,
    post,
    record,
)

pytestmark = pytest.mark.unit

OLD, NEW = 16384, 32768
NAME = f"env:settings:{door_overlay.NODE_NAME}"
# Between the two bounds: refused by the old one, admitted by the new one. JSON allows the trailing space.
BODY = batch(record()).ljust(OLD + 1)


class Client:
    """The two calls the Valkey store makes; ``reads`` counts them and ``down`` makes a read fail."""

    def __init__(self) -> None:
        self.held: dict[str, str] = {}
        self.reads = 0
        self.down = False
        self.gate: asyncio.Event | None = None

    async def get(self, name: str, /) -> str | None:
        self.reads += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.down:
            raise ConnectionError("private-address:6379 refused")
        return self.held.get(name)

    async def set(self, name: str, value: str, /) -> object:
        self.held[name] = value
        return True

    def hold(self, digest: str, document: Mapping[str, Any]) -> None:
        self.held[NAME] = json.dumps({"digest": digest, "document": document})


@pytest.fixture
def door(monkeypatch: pytest.MonkeyPatch) -> tuple[BatchIngestApp, Client]:
    client = Client()
    client.hold("a", overlay_document())
    monkeypatch.setattr(
        door_overlay,
        "declared_store_from_inputs",
        lambda _name, _environ: ValkeyOverlayStore(client, key_prefix="env:settings"),
    )
    loaded = make_overlay()
    app = BatchIngestApp(
        overlay=loaded,
        claims=LabJwksClaims(loaded.claims),
        bindings=OverlayBindings(loaded),
        publisher=FakePublisher(),
        path_prefix=PREFIX,
        mount_max_body_bytes=MOUNT_CEILING,
        read_record=door_overlay.record_reader({}),
    )
    return app, client


async def settle(app: BatchIngestApp) -> None:
    assert app._reading is not None
    await app._reading


async def status(app: BatchIngestApp) -> int:
    """A request's answer, once the read it started has ended."""
    answer = (await post(app, BODY)).status
    await settle(app)
    return answer


async def test_a_raised_bound_applies_without_a_restart_and_so_does_the_undo(
    door: tuple[BatchIngestApp, Client],
) -> None:
    app, client = door
    assert await status(app) == 413
    client.hold("b", overlay_document(max_body_bytes=NEW))
    # The request that starts the read is judged by the bounds it began with.
    assert await status(app) == 413
    assert await status(app) == 202
    client.hold("a", overlay_document())
    assert [await status(app), await status(app)] == [202, 413]


async def test_a_request_keeps_the_bounds_it_began_with(
    door: tuple[BatchIngestApp, Client],
) -> None:
    """A chunked request that begins under the old bound is held to it, though the new one arrives while it uploads."""
    app, client = door
    client.hold("b", overlay_document(max_body_bytes=NEW))

    async def after_the_read() -> None:
        await settle(app)

    began_before = await post(
        app, chunks=[BODY], content_length=None, receive_hook=after_the_read
    )
    began_after = await post(app, chunks=[BODY], content_length=None)
    assert (began_before.status, began_after.status) == (413, 202)
    assert (app._gate.requests, app._gate.reserved_bytes) == (0, 0)


async def test_the_in_flight_bounds_follow_too(
    door: tuple[BatchIngestApp, Client],
) -> None:
    app, client = door
    client.hold("b", overlay_document(max_inflight_requests=1))
    await status(app)
    assert app._gate.try_reserve(1)
    assert not app._gate.try_reserve(1)


async def test_no_request_waits_for_the_store_and_reads_do_not_pile_up(
    door: tuple[BatchIngestApp, Client],
) -> None:
    app, client = door
    client.gate = asyncio.Event()
    for _ in range(3):
        assert (await post(app, batch(record()))).status == 202
    assert client.reads == 1
    client.gate.set()
    await settle(app)


@pytest.mark.parametrize(
    "limits",
    [
        # Above the mount's own ceiling; above what the in-flight bound holds; not a number.
        {"max_body_bytes": MOUNT_CEILING + 1},
        {"max_body_bytes": NEW, "max_inflight_bytes": NEW},
        {"max_body_bytes": "value-not-for-a-log"},
    ],
)
async def test_a_record_the_door_cannot_honour_leaves_the_bounds_and_is_named_once(
    door: tuple[BatchIngestApp, Client],
    limits: dict[str, object],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, client = door
    client.hold("b", overlay_document(**limits))
    with caplog.at_level(logging.WARNING):
        assert [await status(app) for _ in range(3)] == [413] * 3
        assert (await post(app, batch(record()))).status == 202
    assert caplog.text.count("bounds were not taken") == 1
    assert "value-not-for-a-log" not in caplog.text


async def test_a_store_that_does_not_answer_leaves_the_door_serving(
    door: tuple[BatchIngestApp, Client], caplog: pytest.LogCaptureFixture
) -> None:
    app, client = door
    client.down = True
    with caplog.at_level(logging.WARNING):
        assert await status(app) == 413
        assert (await post(app, batch(record()))).status == 202
        await settle(app)
    assert "private-address" not in caplog.text
    client.down = False
    client.hold("b", overlay_document(max_body_bytes=NEW))
    assert [await status(app), await status(app)] == [413, 202]


async def test_a_store_that_hangs_is_given_up_and_read_again(
    door: tuple[BatchIngestApp, Client],
) -> None:
    app, client = door
    client.gate = asyncio.Event()
    assert await status(app) == 413
    client.gate = None
    client.hold("b", overlay_document(max_body_bytes=NEW))
    assert [await status(app), await status(app)] == [413, 202]
