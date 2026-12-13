# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The harness delegation dispatch reads its result without joining a consumer group (OMN-27461).

One consumer group per harness delegation left Empty groups on the dev broker until offset retention expired them.
The result is read once, so the dispatch reads the completed topic with ``subscribe_ungrouped`` (the pattern of
OMN-21818 and the overlay setting reply): the listener is up before the command is published and nothing is left on
the broker. The fake broker records every group a ``subscribe(..., group_id=...)`` would create.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.routing import routing_tiers_path as rtp
from omnimarket.models.model_harness_backend_call import (
    ModelHarnessBackendCallRequest,
    ModelHarnessBackendCallResult,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_delegation_dispatch import (
    HarnessDelegationDispatch,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    load_runtime_delegation_dispatch_config,
)

pytestmark = pytest.mark.unit


class _Message:
    def __init__(self, value: bytes) -> None:
        self.value = value


class _Broker:
    def __init__(self, *, ungrouped: bool) -> None:
        self.groups: set[tuple[str, str]] = set()
        self.listeners: dict[str, Callable[[Any], Awaitable[None]]] = {}
        if not ungrouped:
            self.subscribe_ungrouped = None  # type: ignore[assignment]

    async def subscribe(
        self,
        topic: str,
        node_identity: object | None = None,
        on_message: Callable[[Any], Awaitable[None]] | None = None,
        *,
        group_id: str,
        auto_offset_reset: str = "latest",
    ) -> Callable[[], Awaitable[None]]:
        assert on_message is not None
        self.groups.add((topic, group_id))
        self.listeners[topic] = on_message
        return self._stop

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[Any], Awaitable[None]]
    ) -> Callable[[], Awaitable[None]]:
        self.listeners[topic] = on_message
        return self._stop

    async def _stop(self) -> None:
        return None

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: object = None
    ) -> None:
        request = ModelHarnessBackendCallRequest.model_validate(
            __import__("json").loads(value)["payload"]
        )
        result = ModelHarnessBackendCallResult(
            request_id=request.request_id, status="completed", ok=True, content="done"
        )
        for listener in self.listeners.values():
            await listener(_Message(result.model_dump_json().encode()))


def _dispatch_once(broker: _Broker) -> dict[str, object]:
    port = HarnessDelegationDispatch(
        event_bus=broker,  # type: ignore[arg-type]
        config=load_runtime_delegation_dispatch_config(),
        overlay=rtp.load_delegation_routing_overlay(),
    )
    return asyncio.run(
        port.dispatch(
            prompt="p",
            task_type="document",
            correlation_id=uuid4(),
            wait=True,
            execution_timeout_seconds=5,
            tenant_id=None,
            backend_id="harness-x",
            attribution=None,
        )
    )


def test_harness_reply_joins_no_group() -> None:
    broker = _Broker(ungrouped=True)
    answer = _dispatch_once(broker)
    # Positive control: the result was heard, through a listener that holds no group.
    assert answer["status"] == "completed"
    assert broker.groups == set()


def test_harness_reads_add_no_groups() -> None:
    broker = _Broker(ungrouped=True)
    for _ in range(50):
        assert _dispatch_once(broker)["status"] == "completed"
    assert broker.groups == set()


def test_bus_without_ungrouped_read_keeps_the_grouped_subscribe() -> None:
    broker = _Broker(ungrouped=False)
    assert _dispatch_once(broker)["status"] == "completed"
    assert len(broker.groups) == 1
