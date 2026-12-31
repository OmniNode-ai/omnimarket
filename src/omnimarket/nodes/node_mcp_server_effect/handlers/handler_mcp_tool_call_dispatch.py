# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dispatch one admitted tools/call onto the bus and return the owning node's typed reply.

Every call re-reads admission from the registry, so a withdrawn row is refused on its next
call. The admitted listing names the command topic and the two reply topics; the handler
keeps one route per tool, keyed on those three topics. A re-registered row with a changed
topic gets a new route that takes every new call, and the old route is retired: it accepts
nothing new and is closed once its in-flight calls have ended. A call is keyed by the
server's own correlation id, ends in exactly one result (reply, failed reply or timeout),
and a reply that arrives after its call ended finds no pending entry and is dropped.
A call its caller cancels publishes one cancel request for its correlation id on the
topic the contract declares. A call that reaches the wait limit with an unknown outcome
names its correlation id, so the caller can read the run instead of sending it again.

The handler imports no bus implementation: it speaks to ``ProtocolMcpBusClient``.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from omnibase_core.models.core.model_envelope_metadata import ModelEnvelopeMetadata
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import BaseModel, ValidationError

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.models.delegation.wire.model_delegation_cancel_request import (
    ModelDelegationCancelRequest,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tool_call_admission import (
    HandlerMcpToolCallAdmission,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tool_dispatch import (
    ModelMcpToolDispatchRequest,
    ModelMcpToolDispatchResult,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    EnumMcpAccessClass,
    ModelMcpToolCallRequest,
    ModelMcpToolListing,
)
from omnimarket.nodes.node_mcp_server_effect.models.refusal import McpServerRefusalError
from omnimarket.nodes.node_mcp_server_effect.ports.protocol_mcp_bus_client import (
    ProtocolMcpBusClient,
    Unsubscribe,
)

DEADLINE_HEADER = "x-onex-deadline"
CONTEXT_FIELDS = frozenset({"agent_id", "correlation_id", "tenant_id"})
SOURCE_TOOL = "node_mcp_server_effect"
TEXT_TIMED_OUT = "MCP tool timed out"
TEXT_TIMED_OUT_UNKNOWN = "MCP tool timed out, outcome unknown"
TEXT_INVALID_ARGUMENTS = "Invalid MCP tool arguments"
PACKAGE = "omnimarket.nodes.node_mcp_server_effect"

_logger = logging.getLogger(__name__)


@dataclass
class _Reply:
    completed: bool
    payload: dict[str, Any]


@dataclass
class _Route:
    """One tool's topics, its subscriptions and the calls still waiting on it."""

    key: tuple[str, str, str]
    pending: dict[UUID, asyncio.Future[_Reply]] = field(default_factory=dict)
    unsubscribes: list[Unsubscribe] = field(default_factory=list)
    retired: bool = False

    async def close(self) -> None:
        unsubscribes, self.unsubscribes = self.unsubscribes, []
        for unsubscribe in reversed(unsubscribes):
            await unsubscribe()


def _topics(listing: ModelMcpToolListing) -> tuple[str, str, str]:
    return (listing.command_topic, listing.completed_topic, listing.failed_topic)


def _model_class(path: str) -> type[BaseModel]:
    module, _, name = path.rpartition(".")
    value = getattr(importlib.import_module(module), name)
    if not isinstance(value, type) or not issubclass(value, BaseModel):
        raise TypeError(f"MCP entry model {path!r} must be a Pydantic model")
    return value


def _error(text: str) -> ModelMcpToolDispatchResult:
    return ModelMcpToolDispatchResult(is_error=True, text=text)


class HandlerMcpToolCallDispatch:
    """Admit, publish with the server's correlation id and deadline, await one terminal."""

    def __init__(
        self,
        admission: HandlerMcpToolCallAdmission | None = None,
        bus: ProtocolMcpBusClient | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        # Constructs with no argument (the boot resolver needs that); a call without a bus
        # client is refused by name in handle.
        self._admission = (
            admission if admission is not None else HandlerMcpToolCallAdmission()
        )
        self._bus = bus
        self._now = now
        self._current: dict[str, _Route] = {}
        self._retiring: list[_Route] = []
        self._cancels: set[asyncio.Task[None]] = set()
        self._lock = asyncio.Lock()

    async def handle(
        self, request: ModelMcpToolDispatchRequest
    ) -> ModelMcpToolDispatchResult:
        if self._bus is None:
            return _error("MCP tool dispatch was built without a bus client")
        try:
            listing = self._admission.handle(
                ModelMcpToolCallRequest(
                    tool_name=request.tool_name,
                    grant=request.grant,
                    overlay=request.overlay,
                )
            ).route
        except McpServerRefusalError as exc:
            await self._withdraw(request.tool_name)
            return _error(str(exc))

        if CONTEXT_FIELDS.intersection(request.arguments):
            return _error(TEXT_INVALID_ARGUMENTS)
        correlation_id = uuid4()
        try:
            input_model = _model_class(listing.input_model)
            output_model = _model_class(listing.output_model)
            payload = dict(request.arguments)
            payload.update(
                (name, value)
                for name, value in {
                    "agent_id": str(request.agent_id),
                    "tenant_id": str(request.tenant_id),
                    "correlation_id": correlation_id,
                }.items()
                if name in input_model.model_fields
            )
            command = input_model.model_validate(payload, by_alias=False, by_name=True)
        except ValidationError:
            return _error(TEXT_INVALID_ARGUMENTS)

        deadline = self._now() + timedelta(seconds=listing.timeout_seconds)
        envelope = ModelEventEnvelope[dict[str, Any]](
            payload=command.model_dump(mode="json"),
            correlation_id=correlation_id,
            tenant_id=str(request.tenant_id),
            source_tool=SOURCE_TOOL,
            event_type=listing.command_topic,
            timeout_seconds=listing.timeout_seconds,
            metadata=ModelEnvelopeMetadata(
                headers={DEADLINE_HEADER: deadline.isoformat()}
            ),
        )

        future: asyncio.Future[_Reply] = asyncio.get_running_loop().create_future()
        route = await self._route_for(listing)
        route.pending[correlation_id] = future
        try:
            await self._bus.publish(
                listing.command_topic,
                str(correlation_id).encode(),
                envelope.model_dump_json().encode(),
            )
            reply = await asyncio.wait_for(future, timeout=listing.timeout_seconds)
        except TimeoutError:
            if listing.access_class is EnumMcpAccessClass.READ:
                return _error(TEXT_TIMED_OUT)
            return _error(
                f"{TEXT_TIMED_OUT_UNKNOWN}; correlation_id={correlation_id}. "
                "Read that run before sending the call again."
            )
        except asyncio.CancelledError:
            # A task of its own: the cancelled scope would cancel an await here.
            cancel = ModelDelegationCancelRequest(
                correlation_id=correlation_id, tenant_id=str(request.tenant_id)
            )
            task = asyncio.create_task(self._publish_cancel(cancel))
            self._cancels.add(task)
            task.add_done_callback(self._cancels.discard)
            raise
        finally:
            route.pending.pop(correlation_id, None)
            if route.retired and not route.pending:
                await route.close()
                if route in self._retiring:
                    self._retiring.remove(route)

        if not reply.completed:
            error = reply.payload.get("error")
            return _error(
                error if isinstance(error, str) else json.dumps(reply.payload)
            )
        try:
            result = output_model.model_validate(reply.payload)
        except ValidationError:
            return _error("MCP tool reply did not match its output model")
        return ModelMcpToolDispatchResult(
            is_error=False,
            text=result.model_dump_json(),
            structured_content=result.model_dump(mode="json"),
        )

    async def _publish_cancel(self, cancel: ModelDelegationCancelRequest) -> None:
        correlation_id = cancel.correlation_id
        topic = str(packaged_contract_value(PACKAGE, "event_bus", "publish_topics")[0])
        envelope = ModelEventEnvelope[dict[str, Any]](
            payload=cancel.model_dump(mode="json"),
            correlation_id=correlation_id,
            tenant_id=cancel.tenant_id,
            source_tool=SOURCE_TOOL,
            event_type=".".join(topic.split(".")[2:4]),
        )
        if self._bus is None:
            return
        try:
            await self._bus.publish(
                topic,
                str(correlation_id).encode(),
                envelope.model_dump_json().encode(),
            )
        except Exception:
            _logger.exception(
                "cancel request not published: correlation_id=%s", correlation_id
            )

    async def _route_for(self, listing: ModelMcpToolListing) -> _Route:
        async with self._lock:
            current = self._current.get(listing.tool_name)
            if current is not None and current.key == _topics(listing):
                return current
            if current is not None:
                self._retire(current)
            route = _Route(key=_topics(listing))
            _, completed, failed = route.key
            bus = self._bus
            if bus is None:
                raise TypeError("MCP tool dispatch was built without a bus client")
            route.unsubscribes.append(
                await bus.subscribe(completed, self._receiver(route, True))
            )
            route.unsubscribes.append(
                await bus.subscribe(failed, self._receiver(route, False))
            )
            self._current[listing.tool_name] = route
            return route

    def _retire(self, route: _Route) -> None:
        route.retired = True
        self._retiring.append(route)

    async def _withdraw(self, tool_name: str) -> None:
        """A refused tool keeps no route that could take a new call."""
        async with self._lock:
            route = self._current.pop(tool_name, None)
            if route is None:
                return
            route.retired = True
            if route.pending:
                self._retiring.append(route)
            else:
                await route.close()

    @staticmethod
    def _receiver(route: _Route, completed: bool) -> Any:
        async def on_message(raw: bytes) -> None:
            try:
                envelope = json.loads(raw)
                correlation_id = UUID(str(envelope["correlation_id"]))
                payload = envelope.get("payload")
            except (ValueError, KeyError, TypeError):
                return
            future = route.pending.get(correlation_id)
            if future is None or future.done():
                return
            future.set_result(
                _Reply(completed, payload if isinstance(payload, dict) else {})
            )

        return on_message

    async def close(self) -> None:
        await asyncio.gather(*self._cancels)
        for route in [*self._current.values(), *self._retiring]:
            await route.close()
        self._current.clear()
        self._retiring.clear()
