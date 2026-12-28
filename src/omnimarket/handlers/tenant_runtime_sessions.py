# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which machines a tenant holds, read from the gateway's own session events on the bus.

A machine attaches with its tenant's token and the gateway publishes one session event per attach, heartbeat and end. The
tenant on that event came from the verified token and ``edge_instance_id`` is the name the machine gave itself, so the
two together are the binding. Read per request from the bus, the answer is the same before and after a restart.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from omnimarket.models.model_runtime_session_event import ModelRuntimeSessionEvent
from omnimarket.protocols.protocol_bus_record_reader import ProtocolBusRecordReader

_ATTACHED_EVENTS = frozenset({"ATTACHED", "HEARTBEAT_OK", "HEARTBEAT_DEGRADED"})


def session_event(value: bytes) -> ModelRuntimeSessionEvent | None:
    """The session event inside one gateway response envelope, or None when the record carries none."""
    try:
        envelope = json.loads(value)
        return ModelRuntimeSessionEvent.model_validate(
            envelope["payload"]["session_event"]
        )
    except (ValueError, KeyError, TypeError, ValidationError):
        return None


class SessionRuntimeDirectory:
    """A tenant holds a machine while a session that machine attached in the window has not ended."""

    def __init__(
        self,
        reader: ProtocolBusRecordReader,
        *,
        topic: str,
        window_s: float,
        away_window_s: float | None = None,
    ) -> None:
        self._reader = reader
        self._topic = topic
        self._window = timedelta(seconds=window_s)
        self._away_window = (
            timedelta(seconds=away_window_s) if away_window_s is not None else None
        )

    async def _attached(self, tenant_id: str) -> dict[str, ModelRuntimeSessionEvent]:
        """The newest attached event of each machine the tenant holds, by machine name."""
        latest: dict[str, ModelRuntimeSessionEvent] = {}
        since = datetime.now(UTC) - self._window
        for record in await self._reader.read_since(self._topic, since):
            event = session_event(record.value)
            if event is None or event.tenant_id != tenant_id:
                continue
            seen = latest.get(event.session_id)
            if seen is None or event.emitted_at >= seen.emitted_at:
                latest[event.session_id] = event
        newest: dict[str, ModelRuntimeSessionEvent] = {}
        for event in latest.values():
            if event.event_type not in _ATTACHED_EVENTS:
                continue
            held = newest.get(event.edge_instance_id)
            if held is None or event.emitted_at >= held.emitted_at:
                newest[event.edge_instance_id] = event
        return newest

    async def session_of(
        self, tenant_id: str, runtime_id: str
    ) -> ModelRuntimeSessionEvent | None:
        """The newest attached event of one machine, or None when the tenant does not hold it."""
        return (await self._attached(tenant_id)).get(runtime_id)

    async def holds(self, tenant_id: str, runtime_id: str) -> bool:
        return runtime_id in await self._attached(tenant_id)

    async def runtimes_for(self, tenant_id: str) -> frozenset[str]:
        """The machines the tenant holds."""
        return frozenset(await self._attached(tenant_id))

    async def models_for(self, tenant_id: str, runtime_id: str) -> frozenset[str]:
        """The models the machine serves, from its newest attached event; none when it is not held or sent no list."""
        event = (await self._attached(tenant_id)).get(runtime_id)
        return frozenset(event.served_models) if event is not None else frozenset()

    async def models_by_runtime(self, tenant_id: str) -> dict[str, tuple[str, ...]]:
        """Each machine the tenant holds with the models it serves, both in name order, from one read of the bus."""
        attached = await self._attached(tenant_id)
        return {
            runtime_id: tuple(sorted(attached[runtime_id].served_models))
            for runtime_id in sorted(attached)
        }

    async def away_machine(self, tenant_id: str) -> str | None:
        """The tenant's machine that served models in the away window but is no longer held, or None when none."""
        if self._away_window is None:
            return None
        since = datetime.now(UTC) - self._away_window
        newest: dict[str, ModelRuntimeSessionEvent] = {}
        served: set[str] = set()
        for record in await self._reader.read_since(self._topic, since):
            event = session_event(record.value)
            if event is None or event.tenant_id != tenant_id:
                continue
            seen = newest.get(event.edge_instance_id)
            if seen is None or event.emitted_at >= seen.emitted_at:
                newest[event.edge_instance_id] = event
            if event.served_models:
                served.add(event.edge_instance_id)
        attached = await self._attached(tenant_id)
        away = [name for name in served if name not in attached]
        if not away:
            return None
        return max(away, key=lambda name: newest[name].emitted_at)


__all__ = ["SessionRuntimeDirectory", "session_event"]
