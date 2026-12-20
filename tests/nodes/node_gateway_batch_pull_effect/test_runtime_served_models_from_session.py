# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27803 AC5: the models a tenant machine serves come from its newest attached gateway session event."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from omnimarket.handlers.container.container_bus_record_reader import (
    bind_bus_record_reader,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.runtime_sessions import (
    SessionRuntimeDirectory,
    session_event,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1, T2
from tests.nodes.node_gateway_batch_pull_effect.fakes import SETTINGS, Bus


def _directory(bus: Bus) -> SessionRuntimeDirectory:
    return SessionRuntimeDirectory(
        bind_bus_record_reader(bus.event_bus),
        topic=SETTINGS.session_topic,
        window_s=SETTINGS.attached_window_s,
    )


async def test_runtime_served_models_from_session_attached_with_list_answers_it() -> (
    None
):
    bus = await Bus().start()
    await bus.session(T1, "edge-1", served_models=("m-a", "m-b"))
    directory = _directory(bus)
    assert await directory.models_for(T1, "edge-1") == frozenset({"m-a", "m-b"})


async def test_runtime_served_models_from_session_newest_attached_event_wins() -> None:
    bus = await Bus().start()
    now = datetime.now(UTC)
    await bus.session(
        T1, "edge-1", at=now - timedelta(seconds=10), served_models=("m-a",)
    )
    await bus.session(T1, "edge-1", "HEARTBEAT_OK", at=now, served_models=("m-b",))
    assert await _directory(bus).models_for(T1, "edge-1") == frozenset({"m-b"})


async def test_runtime_served_models_from_session_other_tenant_answers_empty() -> None:
    bus = await Bus().start()
    await bus.session(T1, "edge-1", served_models=("m-a",))
    assert await _directory(bus).models_for(T2, "edge-1") == frozenset()


async def test_runtime_served_models_from_session_ended_session_answers_empty() -> None:
    bus = await Bus().start()
    now = datetime.now(UTC)
    await bus.session(
        T1, "edge-1", at=now - timedelta(seconds=10), served_models=("m-a",)
    )
    await bus.session(T1, "edge-1", "ENDED", at=now)
    assert await _directory(bus).models_for(T1, "edge-1") == frozenset()


async def test_runtime_served_models_from_session_attached_without_list_serves_none() -> (
    None
):
    bus = await Bus().start()
    await bus.session(T1, "edge-1")
    assert await _directory(bus).models_for(T1, "edge-1") == frozenset()


async def test_runtime_served_models_from_session_runtimes_for_lists_held_machines() -> (
    None
):
    bus = await Bus().start()
    await bus.session(T1, "edge-1", served_models=("m-a",))
    await bus.session(T1, "edge-2")
    await bus.session(T2, "edge-b")
    assert await _directory(bus).runtimes_for(T1) == frozenset({"edge-1", "edge-2"})


def test_runtime_served_models_from_session_event_without_the_field_parses() -> None:
    event = {
        "event_type": "ATTACHED",
        "session_id": "s",
        "tenant_id": T1,
        "edge_instance_id": "edge-1",
        "emitted_at": datetime.now(UTC).isoformat(),
    }
    parsed = session_event(json.dumps({"payload": {"session_event": event}}).encode())
    assert parsed is not None
    assert parsed.served_models == ()
