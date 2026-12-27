# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The harness reply read joins no consumer group and ends with its request (OMN-26905).

Measured on the lab dev lane (2026-12-23): the waiter opened a consumer group per
request. The bus gives every consumer a static member id, so the member stayed in
the group after the request had ended, and each one counted against the broker's
readiness. A one-shot reply read joins no group (``subscribe_ungrouped``,
OMN-17427), so there is no member to leave behind, whatever the outcome.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    RuntimeDelegationDispatchPort,
    load_runtime_delegation_dispatch_config,
)
from tests.unit.delegation.harness_support_omn26219 import load_overlay
from tests.unit.delegation.test_harness_execute_producer_omn26220 import (
    HARNESS_BACKEND,
    LoopbackBus,
    accepted,
    refused,
)

pytestmark = pytest.mark.unit


class UngroupedLoopbackBus(LoopbackBus):
    """A loopback bus that also reads with no group, as both runtime buses do."""

    def __init__(self, answer: Callable[..., Any] | None) -> None:
        super().__init__(answer)
        self.groups: list[str] = []
        self.ungrouped_reads = 0
        self.open_ungrouped_reads = 0

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def subscribe(
        self,
        topic: str,
        node_identity: object | None = None,
        on_message: Callable[[object], Awaitable[None]] | None = None,
        **kwargs: object,
    ) -> Callable[[], Awaitable[None]]:
        self.groups.append(str(kwargs.get("group_id")))
        return await super().subscribe(topic, node_identity, on_message, **kwargs)

    async def subscribe_ungrouped(
        self,
        topic: str,
        on_message: Callable[[object], Awaitable[None]],
    ) -> Callable[[], Awaitable[None]]:
        unsubscribe = await super().subscribe(topic, None, on_message)
        self.ungrouped_reads += 1
        self.open_ungrouped_reads += 1

        async def leave() -> None:
            self.open_ungrouped_reads -= 1
            await unsubscribe()

        return leave


@pytest.mark.parametrize(
    ("answer", "status"),
    [(accepted, "completed"), (refused, "failed"), (None, "timeout")],
    ids=["completed", "refused", "no-reply"],
)
async def test_the_reply_read_joins_no_group_and_ends_with_the_request(
    answer: Callable[..., Any] | None, status: str
) -> None:
    bus = UngroupedLoopbackBus(answer)
    port = RuntimeDelegationDispatchPort(
        event_bus=bus,
        config=load_runtime_delegation_dispatch_config().model_copy(
            update={"wait_timeout_seconds": 1}
        ),
        harness_overlay=load_overlay(),
    )

    result = await port.dispatch(
        prompt="p",
        task_type="document",
        correlation_id=uuid4(),
        max_tokens=None,
        source_file_path=None,
        source_session_id=None,
        wait=True,
        execution_timeout_seconds=1,
        terminal_delivery_margin_seconds=1,
        quality_contract_mode="extend_task_class",
        acceptance_criteria=(),
        tenant_id="omninode",
        backend_id=HARNESS_BACKEND,
    )

    assert result["status"] == status
    assert bus.groups == [], "the reply read joined a consumer group"
    assert bus.ungrouped_reads == 1
    assert bus.open_ungrouped_reads == 0, "the reply read outlived its request"
