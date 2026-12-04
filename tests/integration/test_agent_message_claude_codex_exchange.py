# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two platform clients exchange one message through the agent message topic on the dev lane.

Each side is its own `onex agent-message serve-mcp` process with its own declared lane, the way
a Claude lane and a Codex session each start the server from their MCP registration. The test
needs the dev lane's broker login in the environment of the process that runs it; with none,
the send is refused and the test fails rather than skipping, so a lab run that exchanged
nothing exits non-zero. Hosted CI excludes it with `-m "not kafka"`.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

from omnimarket.nodes.node_agent_message_client_effect.mcp_server import (
    READ_TOOL,
    SEND_TOOL,
)

pytestmark = [pytest.mark.integration, pytest.mark.kafka]

_READ_DEADLINE_SECONDS = 60.0
_POLL_SECONDS = 3.0


def _server(lane: str) -> StdioServerParameters:
    """The group the `agent-message` entry point names, run as `onex agent-message` runs it."""
    return StdioServerParameters(
        command=sys.executable,
        args=[
            "-c",
            "from omnimarket.nodes.node_agent_message_client_effect.cli import "
            "agent_message_group; agent_message_group()",
            "serve-mcp",
            "--bus-lane",
            "dev",
        ],
        env={**os.environ, "ONEX_LANE": lane},
    )


async def _call(session: ClientSession, tool: str, arguments: dict[str, Any]) -> str:
    result = await session.call_tool(tool, arguments)
    text = "".join(b.text for b in result.content if isinstance(b, TextContent))
    assert not result.is_error, f"{tool} refused: {text}"
    return text


async def _read_until(
    session: ClientSession, tool_args: dict[str, Any], token: str
) -> dict[str, Any]:
    deadline = time.monotonic() + _READ_DEADLINE_SECONDS
    while True:
        answer: dict[str, Any] = json.loads(await _call(session, READ_TOOL, tool_args))
        found = [
            m
            for key in ("messages", "unverified")
            for m in answer.get(key, [])
            if token in m.get("text", "")
        ]
        if found:
            return answer
        assert time.monotonic() < deadline, (
            f"nothing carrying {token} reached {tool_args['to']} within "
            f"{_READ_DEADLINE_SECONDS:.0f}s: {answer}"
        )
        await asyncio.sleep(_POLL_SECONDS)


async def _exchange(token: str) -> None:
    claude_lane = f"claude-proof-{token}"
    codex_lane = f"codex-proof-{token}"
    thread = f"proof-{token}"
    async with (
        stdio_client(_server(claude_lane)) as (claude_r, claude_w),
        stdio_client(_server(codex_lane)) as (codex_r, codex_w),
        ClientSession(claude_r, claude_w) as claude,
        ClientSession(codex_r, codex_w) as codex,
    ):
        await claude.initialize()
        await codex.initialize()
        await _call(
            claude,
            SEND_TOOL,
            {
                "to": codex_lane,
                "thread": thread,
                "kind": "question",
                "platform": "claude",
                "text": f"ping {token}",
            },
        )
        await _read_until(codex, {"to": codex_lane, "thread": thread}, f"ping {token}")
        await _call(
            codex,
            SEND_TOOL,
            {
                "to": claude_lane,
                "thread": thread,
                "kind": "answer",
                "platform": "codex",
                "text": f"pong {token}",
            },
        )
        await _read_until(
            claude, {"to": claude_lane, "thread": thread}, f"pong {token}"
        )


def test_claude_side_and_codex_side_exchange_one_message_each_way() -> None:
    asyncio.run(_exchange(uuid.uuid4().hex[:12]))
