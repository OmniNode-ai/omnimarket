# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The row events of an accepted request, published on the serve's own bus and acknowledged (OMN-20539).

The serve answers a command and commits its offset only after the broker acknowledged every row event.
Each event goes through the emit effect's ``handle()`` (topics, enrichment, partition keys), so the bytes
on the wire are the ones the journal drainer sends; only its publish adapter is this serve's bus. An event
is acknowledged when the effect answers ``published``. The effect's spool is a throwaway directory per
request: the database holds the row and the uncommitted command is redelivered, which publishes the same
events with the same ledger_seq. A record left spooled would instead make that redelivery a duplicate.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Protocol

from omnimarket.models.work_ledger_append import ModelBusAppend
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import SpoolOutbox
from omnimarket.nodes.node_work_ledger_append_effect.adapters.row_event_journal import (
    SOURCE,
    RowEvent,
    events_for_rows,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    RowEventUnacknowledgedError,
)


class ProtocolRowEventBus(Protocol):
    """A publish that returns once the broker acknowledged the message."""

    async def publish(self, topic: str, key: bytes | None, value: bytes) -> object: ...


class _BusPublishAdapter:
    """The emit effect's publish boundary on a bus whose event loop runs on another thread."""

    def __init__(
        self,
        bus: ProtocolRowEventBus,
        loop: asyncio.AbstractEventLoop,
        ack_timeout_s: float,
    ) -> None:
        self._ack_timeout_s = ack_timeout_s
        self._bus = bus
        self._loop = loop

    def publish(
        self,
        topic: str,
        payload: object,
        *,
        key: str | None,
        correlation_id: str | None,
        content_event_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        future = asyncio.run_coroutine_threadsafe(
            self._bus.publish(
                topic,
                key.encode("utf-8") if key else None,
                json.dumps(payload).encode("utf-8"),
            ),
            self._loop,
        )
        try:
            future.result(
                self._ack_timeout_s if timeout_seconds is None else timeout_seconds
            )
        finally:
            future.cancel()


class BusAcceptedSink:
    """Publishes each accepted request's row events and waits for the broker.

    ``accepted`` is called on a worker thread, never on ``loop``: it waits for publishes that run there.
    """

    def __init__(
        self,
        bus: ProtocolRowEventBus,
        loop: asyncio.AbstractEventLoop,
        *,
        ack_timeout_s: float,
        source: str = SOURCE,
    ) -> None:
        self._source = source
        self._ack_timeout_s = ack_timeout_s
        self._adapter = _BusPublishAdapter(bus, loop, ack_timeout_s)

    def accepted(self, landed: ModelBusAppend) -> None:
        with tempfile.TemporaryDirectory(prefix="work-ledger-row-events-") as spool:
            # No circuit: a skipped publish is an unanswered command, and the redelivery is the retry.
            emit = HandlerEventEmitEffect(
                spool=SpoolOutbox(Path(spool)),
                publish_adapter=self._adapter,
                drain_budget_seconds=self._ack_timeout_s,
                unreachable_backoff_seconds=0,
            )
            for event in events_for_rows(
                landed.rows, first_seq=landed.ledger_seqs[0], source=self._source
            ):
                self._emit_one(emit, landed, event)

    def _emit_one(
        self, emit: HandlerEventEmitEffect, landed: ModelBusAppend, event: RowEvent
    ) -> None:
        try:
            result = emit.handle(
                ModelEmitRequest(
                    event_type=event.event_type,
                    payload=json.loads(event.payload_json),
                    correlation_id=event.row_id,
                )
            )
        except Exception as exc:
            raise RowEventUnacknowledgedError(
                f"request {landed.request_id}: {event.event_type} not published "
                f"({type(exc).__name__}: {exc})"
            ) from exc
        if not result.published:
            raise RowEventUnacknowledgedError(
                f"request {landed.request_id}: {event.event_type} not acknowledged"
            )


__all__: list[str] = ["BusAcceptedSink"]
