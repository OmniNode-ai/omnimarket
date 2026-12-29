# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The MCP server dispatches an admitted tools/call onto the bus and returns the typed reply (OMN-26844).

The bus is a fake client that satisfies ``ProtocolMcpBusClient``; the node answers on the
completed or failed topic the way the owning node would.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

from omnimarket.nodes.node_mcp_server_effect import handlers as handlers_package
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tool_call_admission import (
    HandlerMcpToolCallAdmission,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tool_call_dispatch import (
    DEADLINE_HEADER,
    HandlerMcpToolCallDispatch,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tools_list import (
    HandlerMcpToolsList,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tool_dispatch import (
    ModelMcpToolDispatchRequest,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    EnumMcpAccessClass,
    EnumMcpRegistrationState,
    ModelMcpGrant,
    ModelMcpOverlay,
    ModelMcpRegistryRow,
    ModelMcpToolEntry,
)

NODE = Path(handlers_package.__file__).parents[0].parent
TENANT = uuid4()
AGENT = uuid4()
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


class In(BaseModel):
    value: str
    correlation_id: UUID | None = None


class Out(BaseModel):
    echoed: str


class FakeBus:
    """An in-memory client: publish reaches the subscribers of the topic."""

    def __init__(self) -> None:
        self.subscribers: dict[str, list[Callable[[bytes], Awaitable[None]]]] = {}
        self.published: list[tuple[str, bytes | None, dict[str, object]]] = []
        self.on_publish: Callable[[str, dict[str, object]], Awaitable[None]] | None = (
            None
        )

    async def publish(self, topic: str, key: bytes | None, value: bytes) -> None:
        envelope = json.loads(value)
        self.published.append((topic, key, envelope))
        for callback in list(self.subscribers.get(topic, [])):
            await callback(value)
        if self.on_publish is not None:
            await self.on_publish(topic, envelope)

    async def subscribe(
        self, topic: str, on_message: Callable[[bytes], Awaitable[None]]
    ) -> Callable[[], Awaitable[None]]:
        self.subscribers.setdefault(topic, []).append(on_message)

        async def unsubscribe() -> None:
            self.subscribers[topic].remove(on_message)

        return unsubscribe

    async def reply(self, topic: str, correlation_id: object, payload: object) -> None:
        await self.publish(
            topic,
            None,
            json.dumps(
                {"correlation_id": str(correlation_id), "payload": payload}
            ).encode(),
        )

    def live_topics(self) -> set[str]:
        return {topic for topic, subs in self.subscribers.items() if subs}


def _row(
    *,
    command: str = "onex.cmd.echo.v1",
    access: EnumMcpAccessClass = EnumMcpAccessClass.READ,
    timeout: int = 1,
    state: EnumMcpRegistrationState = EnumMcpRegistrationState.ACTIVE,
    suffix: str = "",
) -> ModelMcpRegistryRow:
    return ModelMcpRegistryRow(
        node_name="node_echo",
        state=state,
        expose=True,
        tools=(
            ModelMcpToolEntry(
                tool_name="echo",
                description="echo",
                timeout_seconds=timeout,
                input_model=f"{__name__}.In",
                output_model=f"{__name__}.Out",
                command_topic=command,
                completed_topic=f"onex.evt.echo-done{suffix}.v1",
                failed_topic=f"onex.evt.echo-failed{suffix}.v1",
                access_class=access,
            ),
        ),
    )


class Registry:
    def __init__(self, *rows: ModelMcpRegistryRow) -> None:
        self.rows: Sequence[ModelMcpRegistryRow] = rows
        self.reads = 0

    def read_registrations(self) -> Sequence[ModelMcpRegistryRow]:
        self.reads += 1
        return self.rows


def _build(registry: Registry, bus: FakeBus) -> HandlerMcpToolCallDispatch:
    admission = HandlerMcpToolCallAdmission(HandlerMcpToolsList(registry))
    return HandlerMcpToolCallDispatch(admission, bus, now=lambda: NOW)


def _request(value: str = "x") -> ModelMcpToolDispatchRequest:
    return ModelMcpToolDispatchRequest(
        tool_name="echo",
        arguments={"value": value},
        tenant_id=TENANT,
        agent_id=AGENT,
        overlay=ModelMcpOverlay(allowed_tools=frozenset({"echo"})),
        grant=ModelMcpGrant(tool_names=frozenset({"echo"})),
    )


def _answer_with(bus: FakeBus, *, completed: bool, payload: dict[str, object]) -> None:
    async def on_publish(topic: str, envelope: dict[str, object]) -> None:
        if topic.startswith("onex.cmd."):
            done = "echo-done" if completed else "echo-failed"
            await bus.reply(f"onex.evt.{done}.v1", envelope["correlation_id"], payload)

    bus.on_publish = on_publish


async def test_completed_reply_returns_the_typed_output() -> None:
    bus = FakeBus()
    _answer_with(bus, completed=True, payload={"echoed": "x"})
    result = await _build(Registry(_row()), bus).handle(_request())
    assert not result.is_error
    assert result.structured_content == {"echoed": "x"}


async def test_failed_reply_returns_the_nodes_text_as_an_error() -> None:
    bus = FakeBus()
    _answer_with(bus, completed=False, payload={"error": "node said no"})
    result = await _build(Registry(_row()), bus).handle(_request())
    assert result.is_error
    assert result.text == "node said no"
    assert result.structured_content is None


async def test_no_reply_times_out_and_the_late_reply_is_dropped() -> None:
    bus = FakeBus()
    handler = _build(Registry(_row(timeout=1)), bus)
    first = await handler.handle(_request("first"))
    assert first.is_error
    assert first.text == "MCP tool timed out"
    late_correlation = bus.published[0][2]["correlation_id"]

    # A later call is answered; the first call's late reply lands while it waits.
    async def on_publish(topic: str, envelope: dict[str, object]) -> None:
        if topic.startswith("onex.cmd."):
            await bus.reply(
                "onex.evt.echo-done.v1", late_correlation, {"echoed": "LATE"}
            )
            await bus.reply(
                "onex.evt.echo-done.v1",
                envelope["correlation_id"],
                {"echoed": "second"},
            )

    bus.on_publish = on_publish
    second = await handler.handle(_request("second"))
    assert second.structured_content == {"echoed": "second"}


async def test_envelope_carries_the_correlation_id_and_a_deadline() -> None:
    bus = FakeBus()
    _answer_with(bus, completed=True, payload={"echoed": "x"})
    await _build(Registry(_row(timeout=7)), bus).handle(_request())
    topic, key, envelope = bus.published[0]
    assert topic == "onex.cmd.echo.v1"
    assert key == str(envelope["correlation_id"]).encode()
    assert envelope["tenant_id"] == str(TENANT)
    assert envelope["payload"]["correlation_id"] == envelope["correlation_id"]
    assert envelope["payload"]["value"] == "x"
    deadline = envelope["metadata"]["headers"][DEADLINE_HEADER]
    assert datetime.fromisoformat(deadline) == NOW + timedelta(seconds=7)


@pytest.mark.parametrize(
    ("access", "text"),
    [
        (EnumMcpAccessClass.READ, "MCP tool timed out"),
        (EnumMcpAccessClass.WRITE, "MCP tool timed out, outcome unknown"),
        (EnumMcpAccessClass.DESTRUCTIVE, "MCP tool timed out, outcome unknown"),
    ],
)
async def test_timeout_text_depends_on_the_access_class(
    access: EnumMcpAccessClass, text: str
) -> None:
    result = await _build(Registry(_row(access=access)), FakeBus()).handle(_request())
    assert result.is_error
    assert result.text.split(";")[0] == text


async def test_caller_cannot_set_the_servers_context_fields() -> None:
    request = _request().model_copy(
        update={"arguments": {"value": "x", "tenant_id": "t"}}
    )
    bus = FakeBus()
    result = await _build(Registry(_row()), bus).handle(request)
    assert (result.is_error, result.text) == (True, "Invalid MCP tool arguments")
    assert bus.published == []


async def test_admission_is_read_again_and_a_withdrawn_row_is_refused() -> None:
    bus = FakeBus()
    _answer_with(bus, completed=True, payload={"echoed": "x"})
    registry = Registry(_row())
    handler = _build(registry, bus)
    assert not (await handler.handle(_request())).is_error
    reads = registry.reads
    registry.rows = ()
    refused = await handler.handle(_request())
    assert registry.reads > reads
    assert refused.is_error
    assert "tool_not_listed" in refused.text
    assert bus.live_topics() == set()
    registry.rows = (_row(state=EnumMcpRegistrationState.LIVENESS_EXPIRED),)
    assert (await handler.handle(_request())).is_error


async def test_changed_topic_gets_a_new_route_and_the_old_one_finishes_its_calls() -> (
    None
):
    bus = FakeBus()
    registry = Registry(_row(timeout=5))
    handler = _build(registry, bus)
    in_flight = asyncio.create_task(handler.handle(_request("old")))
    while not bus.published:
        await asyncio.sleep(0)
    old_correlation = bus.published[0][2]["correlation_id"]

    registry.rows = (_row(command="onex.cmd.echo2.v1", suffix="2", timeout=5),)

    async def on_publish(topic: str, envelope: dict[str, object]) -> None:
        if topic == "onex.cmd.echo2.v1":
            await bus.reply(
                "onex.evt.echo-done2.v1", envelope["correlation_id"], {"echoed": "new"}
            )

    bus.on_publish = on_publish
    new = await handler.handle(_request("new"))
    assert new.structured_content == {"echoed": "new"}
    commands = [t for t, _, _ in bus.published if t.startswith("onex.cmd.")]
    assert commands == ["onex.cmd.echo.v1", "onex.cmd.echo2.v1"]
    # The old route still listens for its one in-flight call, and only that route.
    assert {"onex.evt.echo-done.v1", "onex.evt.echo-done2.v1"} <= bus.live_topics()

    await bus.reply("onex.evt.echo-done.v1", old_correlation, {"echoed": "old"})
    assert (await in_flight).structured_content == {"echoed": "old"}
    assert "onex.evt.echo-done.v1" not in bus.live_topics()
    assert "onex.evt.echo-done2.v1" in bus.live_topics()


def test_the_node_imports_no_bus_implementation_and_names_no_unwired_state() -> None:
    sources = [
        p for sub in ("handlers", "models", "ports") for p in (NODE / sub).glob("*.py")
    ]
    assert sources
    for path in sources:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"event_bus_(kafka|inmemory)", text), path
    for path in NODE.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".yaml"}:
            assert "not wired" not in path.read_text(encoding="utf-8"), path


async def test_mount_hooks_dispatch_a_call_through_the_bus_client() -> None:
    from types import SimpleNamespace

    from omnimarket.nodes.node_mcp_server_effect.handlers import http_app

    bus = FakeBus()
    _answer_with(bus, completed=True, payload={"echoed": "x"})
    hooks = http_app.build_hooks(
        Registry(_row()),
        (),
        ModelMcpOverlay(allowed_tools=frozenset({"echo"})),
        bus,
    )
    assert hooks.dispatch is not None
    principal = SimpleNamespace(credential_id=uuid4(), tenant_id=TENANT, agent_id=AGENT)
    result = await hooks.dispatch(principal, "echo", {"value": "x"})
    assert result.structured_content == {"echoed": "x"}
    assert bus.published[0][2]["tenant_id"] == str(TENANT)


async def test_handler_built_with_no_arguments_refuses_by_name_without_a_bus_client() -> (
    None
):
    """The boot resolver builds the handler from injectable params alone (no bus client)."""
    result = await HandlerMcpToolCallDispatch().handle(_request())
    assert result.is_error
    assert result.text == "MCP tool dispatch was built without a bus client"
