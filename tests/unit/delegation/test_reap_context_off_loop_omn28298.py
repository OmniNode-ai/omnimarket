# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28298: the reap context, which reads contract files, is built off the loop."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegate_skill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    DelegationClaimPort,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

pytestmark = pytest.mark.unit


class _FailingDispatchPort:
    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        raise RuntimeError("recorded; no provider in this test")


async def test_reap_context_is_resolved_off_the_loop(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: list[int] = []
    resolve = handler_delegate_skill.resolve_task_class_execution_budget

    def recording_resolve(task_type: str) -> Any:
        threads.append(threading.get_ident())
        return resolve(task_type)

    monkeypatch.setattr(
        handler_delegate_skill,
        "resolve_task_class_execution_budget",
        recording_resolve,
    )
    handler = handler_delegate_skill.HandlerDelegateSkill(
        dispatch_port=cast(
            handler_delegate_skill.ProtocolDelegationDispatchPort,
            _FailingDispatchPort(),
        ),
        idempotency_port=DelegationClaimPort(
            database=SqliteDatabaseAdapter(tmp_path / "claims.sqlite")
        ),
    )
    correlation_id = uuid4()
    delivery = ModelEventEnvelope[object](
        envelope_id=uuid4(),
        payload={},
        correlation_id=correlation_id,
        envelope_timestamp=datetime.now(UTC),
        event_type="omnimarket.delegate-skill",
        source_tool="omn28298-test",
    )
    request = ModelDelegateSkillRequest(
        prompt="Write pytest unit tests for normalize_status.",
        task_type="test",
        source="codex",
        correlation_id=correlation_id,
    )

    with bind_dispatch_envelope(delivery):
        await handler.handle(request)

    # The first resolution is the reap context's, ahead of the claim.
    assert threads
    assert threads[0] != threading.get_ident()
