# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28681 AC2: three deliveries through the delegation writer's real entry.

``DelegationProjectionWriter.handle`` runs on its real delivery host; only the
database connection is a stand-in. This file imports nothing of the decision
node, so it shows the writer's own behaviour.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.delegation.wire.model_delegation_wire_request import (
    ModelDelegationRequest,
)

from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
    CLOUD_RUN_PROMPTS,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    DelegationProjectionWriter,
)
from omnimarket.nodes.node_projection_request_noop_compute.handlers import (
    HandlerProjectionRequestNoopCompute,
)
from omnimarket.projection.runner import BaseProjectionRunner
from omnimarket.protocols.protocol_projection_request_noop import (
    ProtocolProjectionRequestNoop,
)

pytestmark = pytest.mark.unit

_REQUEST_TOPIC = "onex.cmd.omnibase-infra.delegation-request.v1"
_COMPLETED_TOPIC = "onex.evt.omnibase-infra.delegation-completed.v1"
_TENANT = "00000000-0000-4000-8000-000000028681"


@pytest.fixture
def writer(monkeypatch: pytest.MonkeyPatch) -> Iterator[DelegationProjectionWriter]:
    async def connect(self: BaseProjectionRunner) -> None:
        db = AsyncMock()
        db.execute = AsyncMock(return_value=[])
        db.fetchval = AsyncMock(return_value=UUID(_TENANT))
        self._db = db

    async def close(self: BaseProjectionRunner) -> None:
        return None

    monkeypatch.delenv("KAFKA_BOOTSTRAP_SERVERS", raising=False)
    monkeypatch.setattr(BaseProjectionRunner, "_connect_standalone_databases", connect)
    monkeypatch.setattr(BaseProjectionRunner, "_close_standalone_databases", close)
    CLOUD_RUN_PROMPTS.clear()
    container = ModelONEXContainer(enable_service_registry=True)
    asyncio.run(
        container.service_registry.register_instance(
            ProtocolProjectionRequestNoop, HandlerProjectionRequestNoopCompute()
        )
    )
    built = DelegationProjectionWriter(container)
    yield built
    built.close()
    CLOUD_RUN_PROMPTS.clear()


def _deliver(
    writer: DelegationProjectionWriter, topic: str, payload: dict[str, Any]
) -> dict[str, Any]:
    return writer.handle({**payload, "_topic": topic, "_partition": 0, "_offset": 1})


def _request(tenant: str | None = _TENANT) -> dict[str, Any]:
    """The command exactly as the producer's model serialises it."""
    command = ModelDelegationRequest(
        prompt="Summarise the report in three bullets.",
        task_type="document",
        correlation_id=uuid4(),
        emitted_at=datetime(2026, 12, 28, 16, 0, tzinfo=UTC),
        tenant_id=tenant,
    )
    return command.model_dump(mode="json", exclude_none=True)


def test_a_held_request_is_answered_as_skipped(
    writer: DelegationProjectionWriter,
) -> None:
    assert _deliver(writer, _REQUEST_TOPIC, _request()) == {
        "projected": False,
        "projection_noop_reason": "skipped",
    }


def test_a_request_without_a_tenant_carries_no_reason(
    writer: DelegationProjectionWriter,
) -> None:
    result = _deliver(writer, _REQUEST_TOPIC, _request(tenant=None))
    assert result == {"projected": False}


def test_a_completed_terminal_that_writes_carries_no_reason(
    writer: DelegationProjectionWriter,
) -> None:
    terminal = {
        "tenant_id": _TENANT,
        "correlation_id": str(uuid4()),
        "task_type": "document",
        "model_used": "model-x",
        "content": "three bullets",
        "quality_passed": True,
        "quality_score": 0.98,
        "latency_ms": 1200,
        "prompt_tokens": 144,
        "completion_tokens": 593,
        "total_tokens": 737,
        "fallback_to_claude": False,
        "operational_outcome": "completed",
        "content_verdict": "usable",
    }
    assert _deliver(writer, _COMPLETED_TOPIC, terminal) == {"projected": True}
