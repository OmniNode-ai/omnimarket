# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stopped tools/call asks for its run to stop; a timed-out one names it (OMN-28711)."""

from __future__ import annotations

import asyncio

import pytest

from omnimarket.models.delegation.wire.model_delegation_cancel_request import (
    ModelDelegationCancelRequest,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    EnumMcpAccessClass,
)
from tests.nodes.node_mcp_server_effect.test_handler_mcp_tool_call_dispatch_omn26844 import (
    TENANT,
    FakeBus,
    Registry,
    _answer_with,
    _build,
    _request,
    _row,
)

pytestmark = pytest.mark.unit

_CANCEL_TOPIC = "onex.cmd.omnimarket.delegation-cancel.v1"


def _cancels(bus: FakeBus) -> list[dict[str, object]]:
    return [env for topic, _, env in bus.published if topic == _CANCEL_TOPIC]


async def test_mcp_tool_call_cancelled_publishes_cancel() -> None:
    bus = FakeBus()
    handler = _build(Registry(_row(timeout=30)), bus)
    call = asyncio.create_task(handler.handle(_request()))
    while not bus.published:
        await asyncio.sleep(0)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await handler.close()

    (cancel,) = _cancels(bus)
    command = bus.published[0][2]
    assert cancel["correlation_id"] == command["correlation_id"]
    payload = ModelDelegationCancelRequest.model_validate(cancel["payload"])
    assert str(payload.correlation_id) == command["correlation_id"]
    assert payload.tenant_id == str(TENANT)


async def test_mcp_tool_call_cancelled_publishes_cancel_only_when_cancelled() -> None:
    bus = FakeBus()
    _answer_with(bus, completed=True, payload={"echoed": "x"})
    handler = _build(Registry(_row()), bus)
    await handler.handle(_request())
    bus.on_publish = None
    await handler.handle(_request())  # times out
    await handler.close()

    assert _cancels(bus) == []


async def test_mcp_tool_call_timeout_names_run() -> None:
    bus = FakeBus()
    handler = _build(Registry(_row(access=EnumMcpAccessClass.WRITE)), bus)

    result = await handler.handle(_request())

    assert result.is_error
    assert "outcome unknown" in result.text
    assert f"correlation_id={bus.published[0][2]['correlation_id']}" in result.text
