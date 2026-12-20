# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The batch pull handler: the caller's tenant, the caller's machine, then the bus from the caller's cursor.

It holds no record and no progress between two calls. Delivery is at least once: the machine says it has a page by
sending that page's cursor on its next call, and until it does the same cursor gives the same records.
"""

from __future__ import annotations

import base64
import json
import logging
import time
from datetime import datetime, timedelta

from omnibase_core.models.contracts.model_ingest_contract import compute_event_id
from pydantic_core import PydanticCustomError

from omnimarket.models.model_bus_record import ModelBusPosition, ModelBusRecord
from omnimarket.nodes.node_gateway_batch_ingest_effect.protocols.protocol_tenant_bindings import (
    ProtocolTenantBindings,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.topic_rules import (
    tenant_binding_refusal,
    wire_topic,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.cursor import (
    CursorRefusedError,
    ModelPullCursor,
    decode_cursor,
    encode_cursor,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.models.model_batch_pull import (
    ModelBatchPullRequest,
    ModelBatchPullResponse,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.models.model_own_machine import (
    ERROR_FAILED,
    ERROR_OFFLINE,
    ERROR_SILENT_PAST_LIMIT,
    ERROR_TENANT,
    ModelOwnMachineCall,
    ModelOwnMachineOutcome,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.overlay import (
    ModelBatchPullSettings,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.protocols.protocol_runtime_directory import (
    ProtocolRuntimeDirectory,
)
from omnimarket.protocols.protocol_bus_record_reader import (
    BusReadUnavailableError,
    ProtocolBusRecordReader,
)

logger = logging.getLogger(__name__)

# The route a machine names on its own answer; the provider it names is the machine itself.
OWN_MACHINE_ROUTE = "own-machine"

# ModelEventHeaders.destination, as the event bus writes it on the wire: the machine the record is for.
DESTINATION_HEADER = "destination"


def _refusal(status: int, reason: str, **extra: object) -> ModelBatchPullResponse:
    return ModelBatchPullResponse(status_code=status, body={"error": reason, **extra})


def addressed_to(record: ModelBusRecord, runtime_id: str) -> bool:
    """True when the record names this machine, and only this machine, as its destination."""
    named = [value for name, value in record.headers if name == DESTINATION_HEADER]
    return named == [runtime_id.encode("utf-8")]


def wire_item(record: ModelBusRecord, canonical_topic: str) -> dict[str, object] | None:
    """The record as the batch ingest door takes one, or None when that shape cannot carry its headers."""
    try:
        headers = {name: value.decode("utf-8") for name, value in record.headers}
        event_id = compute_event_id(
            canonical_topic, record.key, record.value, record.headers
        )
    except (UnicodeDecodeError, PydanticCustomError):
        return None
    if len(headers) != len(record.headers):
        return None
    return {
        "event_id": event_id,
        "topic": canonical_topic,
        "key": None if record.key is None else base64.b64encode(record.key).decode(),
        "headers": headers,
        "value": base64.b64encode(record.value).decode(),
    }


def _answer_of(call: ModelOwnMachineCall, value: bytes) -> dict[str, object] | None:
    """The response payload in one record when this machine, and no other, gave it for this call."""
    try:
        payload = json.loads(value)["payload"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(payload, dict) or payload.get("correlation_id") != str(
        call.correlation_id
    ):
        return None
    if (
        payload.get("route") != OWN_MACHINE_ROUTE
        or payload.get("provider") != call.runtime_id
    ):
        return None
    return payload


def _token(payload: dict[str, object], name: str) -> int | None:
    value = payload.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class _Page:
    """The answer being built: the records taken so far and the place after the last record looked at."""

    def __init__(
        self,
        *,
        runtime_id: str,
        canonical: dict[str, str],
        next_offsets: dict[str, dict[int, int]],
        max_records: int,
        max_bytes: int,
    ) -> None:
        self._runtime_id = runtime_id
        self._canonical = canonical
        self._max_records = max_records
        self._bytes_left = max_bytes
        self.next_offsets = next_offsets
        self.items: list[dict[str, object]] = []
        self.full = False

    def take(self, record: ModelBusRecord) -> bool:
        """Look at one record; False, with the place unmoved, when the page has no room for it."""
        topic = self._canonical[record.topic]
        if addressed_to(record, self._runtime_id):
            item = wire_item(record, topic)
            if item is None:
                logger.error(
                    "batch pull: %s[%d] offset %d has headers the wire shape cannot carry; it is passed over",
                    record.topic,
                    record.partition,
                    record.offset,
                )
            else:
                size = len(json.dumps(item))
                if self.items and size > self._bytes_left:
                    self.full = True
                    return False
                self._bytes_left -= size
                self.items.append(item)
        self.next_offsets.setdefault(topic, {})[record.partition] = record.offset + 1
        self.full = len(self.items) >= self._max_records
        return not self.full


class HandlerGatewayBatchPull:
    """Handles one verified pull: `handle(request) -> response`."""

    def __init__(
        self,
        *,
        settings: ModelBatchPullSettings,
        bindings: ProtocolTenantBindings,
        reader: ProtocolBusRecordReader,
        runtimes: ProtocolRuntimeDirectory,
    ) -> None:
        self._settings = settings
        self._bindings = bindings
        self._reader = reader
        self._runtimes = runtimes

    async def handle(self, request: ModelBatchPullRequest) -> ModelBatchPullResponse:
        claims = request.claims
        refused = tenant_binding_refusal(claims, self._bindings)
        if refused is not None:
            return _refusal(403, refused)
        start: dict[str, dict[int, int]] = {}
        if request.cursor is not None:
            if len(request.cursor) > self._settings.max_cursor_chars:
                return _refusal(422, "cursor-invalid")
            try:
                start = decode_cursor(
                    request.cursor,
                    tenant_id=claims.tenant_id,
                    runtime_id=request.runtime_id,
                ).next_offsets
            except CursorRefusedError:
                return _refusal(422, "cursor-invalid")
        try:
            # One answer for an unknown machine and for another tenant's, so a refusal never confirms either.
            if not await self._runtimes.holds(claims.tenant_id, request.runtime_id):
                return _refusal(403, "runtime-not-in-tenant")
            page = await self._read(request, start)
        except BusReadUnavailableError as exc:
            logger.warning("batch pull: %s", exc)
            return _refusal(503, "bus-unavailable", retryable=True)
        if not page.items and page.next_offsets == start:
            return ModelBatchPullResponse(status_code=204)
        cursor = ModelPullCursor(
            tenant_id=claims.tenant_id,
            runtime_id=request.runtime_id,
            next_offsets=page.next_offsets,
        )
        return ModelBatchPullResponse(
            status_code=200,
            body={"records": page.items, "next_cursor": encode_cursor(cursor)},
        )

    async def own_machine_outcome(
        self, call: ModelOwnMachineCall, *, now: datetime
    ) -> ModelOwnMachineOutcome:
        """What became of a delegation addressed to one machine of the caller's tenant, read from the bus alone.

        Only an answer that machine gave, under this tenant's own prefix, ends a call as answered. A machine that is no
        longer attached, or has said nothing by the time limit, ends it with a named error; nothing here hands the call
        to another machine or to a cloud model.
        """
        claims = call.claims
        if tenant_binding_refusal(claims, self._bindings) is not None:
            return ModelOwnMachineOutcome(status="failed", error=ERROR_TENANT)
        topic = wire_topic(claims.tenant_slug, self._settings.response_topic)
        for record in await self._reader.read_since(topic, call.started_at):
            payload = _answer_of(call, record.value)
            if payload is None:
                continue
            if payload.get("error_message"):
                return ModelOwnMachineOutcome(
                    status="failed", error=ERROR_FAILED, machine=call.runtime_id
                )
            model = payload.get("model_used")
            return ModelOwnMachineOutcome(
                status="answered",
                model=model if isinstance(model, str) else None,
                machine=call.runtime_id,
                prompt_tokens=_token(payload, "prompt_tokens"),
                completion_tokens=_token(payload, "completion_tokens"),
                total_tokens=_token(payload, "total_tokens"),
            )
        if not await self._runtimes.holds(claims.tenant_id, call.runtime_id):
            return ModelOwnMachineOutcome(status="failed", error=ERROR_OFFLINE)
        if now >= call.started_at + timedelta(seconds=call.time_limit_s):
            return ModelOwnMachineOutcome(
                status="failed", error=ERROR_SILENT_PAST_LIMIT
            )
        return ModelOwnMachineOutcome(status="pending")

    async def _read(
        self, request: ModelBatchPullRequest, start: dict[str, dict[int, int]]
    ) -> _Page:
        settings = self._settings
        slug = request.claims.tenant_slug
        # The only topics a pull can name: the declared ones, under the prefix of the verified token's own tenant.
        canonical = {wire_topic(slug, topic): topic for topic in settings.topics}
        positions = tuple(
            ModelBusPosition(topic=wire, partition=partition, offset=offset)
            for wire, topic in canonical.items()
            for partition, offset in start.get(topic, {}).items()
        )
        page = _Page(
            runtime_id=request.runtime_id,
            canonical=canonical,
            next_offsets={topic: dict(held) for topic, held in start.items()},
            max_records=min(
                request.max_records or settings.max_records, settings.max_records
            ),
            max_bytes=settings.max_response_bytes,
        )
        deadline = time.monotonic() + min(request.wait, settings.max_wait_s)
        async with self._reader.open(tuple(canonical), positions) as session:
            while True:
                remaining = max(0.0, deadline - time.monotonic())
                records = await session.poll(
                    max_records=settings.scan_records, wait_s=remaining
                )
                for record in records:
                    if not page.take(record):
                        break
                if page.items or page.full or time.monotonic() >= deadline:
                    return page


__all__ = [
    "DESTINATION_HEADER",
    "OWN_MACHINE_ROUTE",
    "HandlerGatewayBatchPull",
    "addressed_to",
    "wire_item",
]
