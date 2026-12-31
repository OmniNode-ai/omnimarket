# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An MCP client's cancel notification reaches the bus as one cancel request (OMN-28711).

The mounted app is the served one: the client sends ``notifications/cancelled`` for its
own running ``tools/call`` in the same session.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Sequence
from typing import Any

import pytest
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.nodes.node_mcp_server_effect.handlers import http_app
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    ModelMcpOverlay,
    ModelMcpRegistryRow,
)
from tests.nodes.node_mcp_server_effect.test_mounted_tools_call_bus_omn26844 import (
    AGENT,
    AGENT_HEADER,
    KEY,
    _environ,
    _node,
    _Reader,
    _resolve,
    _served,
)

pytestmark = pytest.mark.unit

_CANCEL_TOPIC = "onex.cmd.omnimarket.delegation-cancel.v1"


class _SlowReader(_Reader):
    def read_registrations(self) -> Sequence[ModelMcpRegistryRow]:
        (row,) = super().read_registrations()
        tool = row.tools[0].model_copy(update={"timeout_seconds": 60})
        return (row.model_copy(update={"tools": (tool,)}),)


async def test_mcp_tool_call_cancelled_publishes_cancel_from_the_mounted_server() -> (
    None
):
    bus = EventBusInmemory()
    await bus.start()
    cancels: list[dict[str, Any]] = []

    async def on_cancel(message: Any) -> None:
        cancels.append(json.loads(message.value))

    try:
        seen = await _node(bus, topic=None, payload={})
        await bus.subscribe(_CANCEL_TOPIC, on_message=on_cancel, group_id="cancel")
        app = http_app.create_mounted_app(
            await _resolve(bus),
            environ=_environ(),
            reader=_SlowReader(),
            overlay=ModelMcpOverlay(allowed_tools=frozenset({"echo"})),
        )
        async with _served(app) as client:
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
            headers["mcp-session-id"] = initialize.headers["mcp-session-id"]
            headers["mcp-protocol-version"] = "2025-06-18"
            await client.post(
                "/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            call = asyncio.create_task(
                client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "echo", "arguments": {"value": "x"}},
                    },
                )
            )
            async with asyncio.timeout(20):
                while not seen:
                    await asyncio.sleep(0.01)
            await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 2, "reason": "stopped by the user"},
                },
            )
            async with asyncio.timeout(20):
                while not cancels:
                    await asyncio.sleep(0.01)
            call.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await call
        assert [c["correlation_id"] for c in cancels] == [seen[0]["correlation_id"]]
    finally:
        await bus.close()
