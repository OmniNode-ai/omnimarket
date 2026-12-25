# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3 of OMN-26464: an undeclared workflow_type leaves no store row and no message for its request id.

Exemplar: tests/nodes/node_workflow_gateway_effect/test_error_chain_workflow_gateway.py (refusals publish nothing).
That test reads the publisher only; this one reads the store as well and looks for the refused request's own
correlation id in every call and every published wire, on any topic.
"""

from __future__ import annotations

from uuid import uuid4

import httpx
import pytest

from omnimarket.nodes.node_workflow_gateway_effect.handlers.http_app import create_app
from tests.nodes.node_workflow_gateway_effect.fakes import (
    API_KEY_HEADER,
    KEY_A,
    build_gateway,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("workflow_type", ["nope", "delegation-inference-typo", ""])
async def test_undeclared_workflow_type_leaves_no_row_and_no_message(
    workflow_type: str,
) -> None:
    gateway = build_gateway()
    refused_id = uuid4()
    transport = httpx.ASGITransport(app=create_app(dependencies=gateway.deps))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://runtime"
    ) as client:
        response = await client.post(
            "/v1/workflows",
            json={
                "workflow_type": workflow_type,
                "correlation_id": str(refused_id),
                "payload": {"prompt": "hello"},
            },
            headers={API_KEY_HEADER: KEY_A},
        )
    assert response.status_code == 400
    assert gateway.publisher.published == []
    assert gateway.store._rows == {}
    for call in ("admit", "set_status", "record_rate_limit_exceeded"):
        assert call not in gateway.store.calls
    assert str(refused_id) not in repr(gateway.store.calls)
    assert str(refused_id) not in response.text


async def test_control_a_declared_type_does_leave_a_row_and_a_message() -> None:
    from tests.nodes.node_workflow_gateway_effect.fakes import SKILL_PAYLOAD

    gateway = build_gateway()
    transport = httpx.ASGITransport(app=create_app(dependencies=gateway.deps))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://runtime"
    ) as client:
        response = await client.post(
            "/v1/workflows",
            json={"workflow_type": "delegate-skill", "payload": SKILL_PAYLOAD},
            headers={API_KEY_HEADER: KEY_A},
        )
    assert response.status_code == 202
    assert len(gateway.publisher.published) == 1
    assert len(gateway.store._rows) == 1
