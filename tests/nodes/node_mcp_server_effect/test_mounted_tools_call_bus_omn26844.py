# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""tools/call on the mounted server reaches the node over the runtime's bus (OMN-26844).

The mount is built the way the runtime builds it: the contract's declared dependencies are
resolved from a container that holds the runtime's event bus, and the factory the contract
names receives them. The bus is the in-memory bus; a fake node consumes the command topic and
answers on the completed or failed topic.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.runtime.model_domain_plugin import ModelDomainPluginConfig
from omnibase_core.protocols.event_bus import ProtocolEventBusPublisher
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.models.model_http_mount import ModelHttpMount
from omnibase_infra.runtime.contract_dependency_resolver import (
    ContractDependencyResolver,
)
from pydantic import BaseModel

from omnimarket.nodes.node_mcp_server_effect.handlers import http_app
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    EnumMcpRegistrationState,
    ModelMcpOverlay,
    ModelMcpRegistryRow,
    ModelMcpToolEntry,
)
from omnimarket.nodes.node_mcp_server_effect.plugin import PluginMcpRegistryReader

CONTRACT = Path(http_app.__file__).parents[1] / "contract.yaml"
COMMAND = "onex.cmd.omnimarket.mount-echo.v1"
COMPLETED = "onex.evt.omnimarket.mount-echo-done.v1"
FAILED = "onex.evt.omnimarket.mount-echo-failed.v1"
KEY = "fixture-key"
AGENT = UUID(int=7)
AGENT_HEADER = "x-onex-agent-id"


class In(BaseModel):
    value: str
    correlation_id: UUID | None = None


class Out(BaseModel):
    echoed: str


class _Reader:
    def read_registrations(self) -> Sequence[ModelMcpRegistryRow]:
        return (
            ModelMcpRegistryRow(
                node_name="node_echo",
                state=EnumMcpRegistrationState.ACTIVE,
                expose=True,
                tools=(
                    ModelMcpToolEntry(
                        tool_name="echo",
                        description="echo",
                        timeout_seconds=1,
                        input_model=f"{__name__}.In",
                        output_model=f"{__name__}.Out",
                        command_topic=COMMAND,
                        completed_topic=COMPLETED,
                        failed_topic=FAILED,
                        access_class="read",
                    ),
                ),
            ),
        )


async def _resolve(bus: EventBusInmemory) -> Any:
    """The contract's dependencies from a container wired the way the kernel wires it."""
    container = ModelONEXContainer()
    assert container.service_registry is not None
    await container.service_registry.register_instance(ProtocolEventBusPublisher, bus)
    wired = await PluginMcpRegistryReader().wire_handlers(
        ModelDomainPluginConfig(
            container=container,
            event_bus=bus,
            correlation_id=uuid4(),
            input_topic="onex.cmd.omnimarket.unused.v1",
            output_topic="onex.evt.omnimarket.unused.v1",
            consumer_group="unused",
        )
    )
    assert wired.success
    return await ContractDependencyResolver(container).resolve_from_path(CONTRACT)


@asynccontextmanager
async def _served(app: Any) -> Any:
    """Run the ASGI lifespan around an HTTP client, as the runtime's mount does."""
    inbox: asyncio.Queue[dict[str, str]] = asyncio.Queue()
    outbox: asyncio.Queue[dict[str, str]] = asyncio.Queue()
    await inbox.put({"type": "lifespan.startup"})
    task = asyncio.create_task(
        app({"type": "lifespan", "asgi": {"version": "3.0"}}, inbox.get, outbox.put)
    )
    started = await asyncio.wait_for(outbox.get(), 60)
    assert started["type"] == "lifespan.startup.complete", started
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            yield client
    finally:
        await inbox.put({"type": "lifespan.shutdown"})
        await asyncio.wait_for(task, 30)


async def _tools_call(client: httpx.AsyncClient, value: str) -> dict[str, Any]:
    headers = {
        "authorization": f"Bearer {KEY}",
        AGENT_HEADER: str(AGENT),
        "accept": "application/json, text/event-stream",
    }
    initialize = await client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
    )
    assert initialize.status_code == 200, initialize.text
    headers["mcp-session-id"] = initialize.headers["mcp-session-id"]
    headers["mcp-protocol-version"] = "2025-06-18"
    await client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    called = await client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "echo", "arguments": {"value": value}},
        },
    )
    assert called.status_code == 200, called.text
    assert "result" in called.json(), called.json()
    result: dict[str, Any] = called.json()["result"]
    return result


def _environ() -> dict[str, str]:
    mount = http_app.packaged_contract_value(http_app.PACKAGE, "config", "mount")
    entry = {
        "sha256": hashlib.sha256(KEY.encode()).hexdigest(),
        "credential_id": str(uuid4()),
        "tenant_id": str(uuid4()),
        "agent_id": str(AGENT),
    }
    return {
        mount["credentials_env"]: json.dumps([entry]),
        mount["allowed_hosts_env"]: "localhost",
    }


async def _node(
    bus: EventBusInmemory, *, topic: str | None, payload: dict[str, str]
) -> list[dict[str, Any]]:
    """A fake node: record each command and, when ``topic`` is set, answer on it."""
    seen: list[dict[str, Any]] = []

    async def on_command(message: Any) -> None:
        envelope = json.loads(message.value)
        seen.append(envelope)
        if topic is not None:
            reply = {
                "correlation_id": envelope["correlation_id"],
                "payload": payload,
            }
            await bus.publish(topic, None, json.dumps(reply).encode())

    await bus.subscribe(COMMAND, on_message=on_command, group_id="fake-node")
    return seen


async def _call(
    topic: str | None, payload: dict[str, str]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    bus = EventBusInmemory()
    await bus.start()
    try:
        seen = await _node(bus, topic=topic, payload=payload)
        app = http_app.create_mounted_app(
            await _resolve(bus),
            environ=_environ(),
            reader=_Reader(),
            overlay=ModelMcpOverlay(allowed_tools=frozenset({"echo"})),
        )
        async with _served(app) as client:
            return await _tools_call(client, "x"), seen
    finally:
        await bus.close()


def test_the_runtime_passes_the_contract_dependencies_to_the_mount_factory() -> None:
    block = http_app.packaged_contract_value(http_app.PACKAGE, "http_mount")
    mount = ModelHttpMount.from_contract_block(block)
    assert mount is not None
    assert mount.inject_dependencies


async def test_completed_reply_is_the_structured_content_of_tools_call() -> None:
    result, seen = await _call(COMPLETED, {"echoed": "x"})
    assert not result.get("isError"), result
    assert result["structuredContent"] == {"echoed": "x"}
    assert [envelope["payload"]["value"] for envelope in seen] == ["x"]


async def test_failed_reply_is_an_error_with_the_nodes_text() -> None:
    result, _ = await _call(FAILED, {"error": "node said no"})
    assert result["isError"] is True
    assert result["content"][0]["text"] == "node said no"


async def test_no_reply_is_a_timeout() -> None:
    result, seen = await _call(None, {})
    assert result["isError"] is True
    assert result["content"][0]["text"] == "MCP tool timed out"
    assert len(seen) == 1
