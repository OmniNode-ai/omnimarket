# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One review of one completed task, read back over local MCP with no network."""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from mcp import Client

from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
    build_finish,
    build_start,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_registry_projection_rows import (
    HandlerMcpRegistryProjectionRows,
)
from omnimarket.nodes.node_mcp_server_effect.runtime_local_mcp import (
    LocalBusDispatcher,
    LocalToolAdmission,
    create_server,
)
from tests.agent_performance_review.golden_support import GoldenChain, apr_chain

__all__ = ["apr_chain"]

pytestmark = pytest.mark.unit

NODES_ROOT = Path(__file__).resolve().parents[2] / "src" / "omnimarket" / "nodes"
RATINGS = {"run_overall": 5, "quality": 4, "speed": 3, "resource_efficiency": 2}


@pytest.fixture
def socket_deny(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Refuse every Internet connection, datagram and name lookup in this process."""
    attempts: list[object] = []

    def refuse(*args: object, **_kwargs: object) -> Any:
        attempts.append(args)
        raise AssertionError(f"network call attempted: {args!r}")

    for name in ("connect", "connect_ex", "sendto"):
        original = getattr(socket.socket, name)

        def guarded(sock: socket.socket, *args: Any, _original: Any = original) -> Any:
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                refuse(*args)
            return _original(sock, *args)

        monkeypatch.setattr(socket.socket, name, guarded)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    return attempts


def _server(chain: GoldenChain) -> tuple[Any, LocalBusDispatcher]:
    """Serve the two tools from their contracts, as the installed profile does."""
    handlers, projections = {}, []
    for operation, build in (("start", build_start), ("finish", build_finish)):
        node = f"node_agent_performance_review_{operation}_orchestrator"
        contract = yaml.safe_load((NODES_ROOT / node / "contract.yaml").read_text())
        handlers[node] = build(settings_path=chain.settings_path)
        projections.append(
            SimpleNamespace(
                entity_id=node,
                current_state=SimpleNamespace(value="active"),
                capabilities=SimpleNamespace(
                    mcp=SimpleNamespace(
                        expose=True,
                        tools=[SimpleNamespace(**t) for t in contract["mcp"]["tools"]],
                    )
                ),
            )
        )
    registry = LocalToolAdmission(
        HandlerMcpRegistryProjectionRows(lambda: projections),
        handlers,
        {"start_task", "finish_task"},
    )
    dispatcher = LocalBusDispatcher(registry)
    return create_server(registry, dispatcher), dispatcher


def test_socket_deny_fixture_refuses_a_connection(socket_deny: list[object]) -> None:
    with socket.socket() as sock, pytest.raises(AssertionError, match="network call"):
        sock.connect(("127.0.0.1", 9))
    assert socket_deny


def test_agent_reads_back_the_stored_review_over_local_mcp(
    apr_chain: GoldenChain, socket_deny: list[object]
) -> None:
    started = apr_chain.start()
    finished = apr_chain.finish(started.task_id)
    status, body = apr_chain.http(
        finished.review_url,
        "api/submit",
        {
            "goal_met": "yes",
            "failure_reasons": [],
            "ratings": RATINGS,
            "revision": finished.revision,
        },
    )
    assert status == 200, body

    async def read_back() -> dict[str, Any]:
        server, dispatcher = _server(apr_chain)
        try:
            async with Client(server) as client:
                # Replaying the finish call changes nothing and returns the review.
                result = await client.call_tool(
                    "finish_task",
                    {
                        "task_id": started.task_id,
                        "event_id": "golden-finish",
                        "result": "Edited the report",
                    },
                )
        finally:
            await dispatcher.close()
        assert not result.is_error, result.content
        return json.loads(result.content[0].text)

    reply = asyncio.run(read_back())

    assert reply["status"] == "reviewed"
    assert reply["review"]["goal_met"] == "yes"
    assert reply["review"]["ratings"] == RATINGS
    assert reply["delegation_receipt"] is None
    assert not socket_deny
