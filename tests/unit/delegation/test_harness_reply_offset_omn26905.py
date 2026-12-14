# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A harness reply published before the waiter's consumer group is assigned still reaches the waiter (OMN-26905).

The waiting run subscribes with a group of its own (``<prefix>-harness-<request id>``) and a
fresh group starts at the broker's ``auto_offset_reset`` default, ``latest``. A harness
handler that answers fast (a refusal, a cached rung) publishes the reply before the group's
partitions are assigned, so a ``latest`` group starts past the reply, never reads it, and the
run holds its delegation slot until the wait budget ends. The waiter states ``earliest``:
the group is new and the reply is matched by request id, so reading from the start loses
nothing and can no longer skip the reply.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from omnimarket.models.model_harness_backend_call import (
    ModelHarnessBackendCallRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    RuntimeDelegationDispatchPort,
    load_runtime_delegation_dispatch_config,
)
from tests.unit.delegation.harness_support_omn26219 import load_overlay
from tests.unit.delegation.test_harness_execute_producer_omn26220 import (
    HARNESS_BACKEND,
    HARNESS_COMPLETED_TOPIC,
    _topics,
    accepted,
)

pytestmark = pytest.mark.unit


class SlowJoinBus:
    """A broker whose new consumer group is assigned only after the command was published.

    The harness handler answers inside ``publish``; a subscription reads the reply only when
    it asked to start at ``earliest``. A ``latest`` group is positioned after the reply.
    """

    def __init__(self) -> None:
        self.log: list[bytes] = []
        self.pending: list[tuple[str, Callable[[object], Awaitable[None]]]] = []
        self.subscribe_kwargs: list[dict[str, Any]] = []

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: object = None
    ) -> None:
        command, _ = _topics()
        if topic != command:
            return
        request = ModelHarnessBackendCallRequest.model_validate(
            json.loads(value)["payload"]
        )
        envelope = {
            "event_type": "omnimarket.delegation-harness-completed",
            "correlation_id": str(request.request_id),
            "payload": accepted(request).model_dump(mode="json"),
        }
        self.log.append(json.dumps(envelope).encode())
        # The group's partitions are assigned now, after the reply was written.
        for reset, callback in self.pending:
            if reset == "earliest":
                for record in self.log:
                    await callback(SimpleNamespace(value=record))
        self.pending.clear()

    async def subscribe(
        self,
        topic: str,
        node_identity: object | None = None,
        on_message: Callable[[object], Awaitable[None]] | None = None,
        group_id: str | None = None,
        auto_offset_reset: str | None = None,
    ) -> Callable[[], Awaitable[None]]:
        assert on_message is not None
        assert topic == HARNESS_COMPLETED_TOPIC
        self.subscribe_kwargs.append(
            {"group_id": group_id, "auto_offset_reset": auto_offset_reset}
        )
        self.pending.append((auto_offset_reset or "latest", on_message))

        async def unsubscribe() -> None:
            return None

        return unsubscribe


async def delegate(bus: SlowJoinBus, correlation_id: UUID) -> dict[str, object]:
    config = load_runtime_delegation_dispatch_config().model_copy(
        update={"wait_timeout_seconds": 2}
    )
    port = RuntimeDelegationDispatchPort(
        event_bus=cast("Any", bus), config=config, harness_overlay=load_overlay()
    )
    return await port.dispatch(
        prompt="Summarize the facts.",
        task_type="document",
        correlation_id=correlation_id,
        max_tokens=None,
        source_file_path=None,
        source_session_id=None,
        wait=True,
        execution_timeout_seconds=30,
        terminal_delivery_margin_seconds=5,
        quality_contract_mode="extend_task_class",
        acceptance_criteria=(),
        tenant_id="omninode",
        backend_id=HARNESS_BACKEND,
        attribution=None,
    )


async def test_a_reply_published_before_the_group_is_assigned_reaches_the_waiter() -> (
    None
):
    bus = SlowJoinBus()

    result = await delegate(bus, uuid4())

    assert result["status"] == "completed"
    assert result["content"] == "the harness answer"
    assert bus.subscribe_kwargs[0]["auto_offset_reset"] == "earliest"


async def test_the_waiter_group_is_unique_to_its_request() -> None:
    bus = SlowJoinBus()
    correlation_id = uuid4()

    await delegate(bus, correlation_id)

    group = bus.subscribe_kwargs[0]["group_id"]
    assert group.endswith(f"-harness-{correlation_id.hex}")
