# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21344: two concurrent requests from one client both complete inside the class limit.

Two ``onex delegate`` runs started together both waited out 300 s with no
terminal. The delegate-skill handler is the lane's single-flight stage, so two
requests held at once must overlap in the handler and each be given its task
class's own execution limit, never a share of one. A stub provider call takes
a fixed time; both calls are in the provider port at once and the pair
finishes inside the class's execution limit.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, cast
from uuid import uuid4

import pytest

from omnimarket.inference.task_class_authority import (
    resolve_task_class_execution_budget,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillCompleted,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)

pytestmark = pytest.mark.unit

CALL_SECONDS = 0.3


class _SlowPort:
    """A provider call that takes ``CALL_SECONDS`` and records the limit it was given."""

    def __init__(self) -> None:
        self.limits: list[int] = []
        self.running = 0
        self.peak_running = 0

    async def dispatch(self, **kwargs: Any) -> dict[str, object]:
        self.limits.append(kwargs["execution_timeout_seconds"])
        self.running += 1
        self.peak_running = max(self.peak_running, self.running)
        await asyncio.sleep(CALL_SECONDS)
        self.running -= 1
        return {
            "status": "completed",
            "content": "The build passed.",
            "delegated_to": "local-coder",
            "model_name": "fixture-model",
            "quality_gate_passed": True,
            "quality_score": 0.95,
        }


def _request(task_type: str) -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt="Summarize in one sentence: the build passed.",
        task_type=task_type,
        source="claude-code",
        correlation_id=uuid4(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("task_type", ["summarization", "code_generation"])
async def test_two_concurrent_requests_both_complete_within_the_class_limit(
    task_type: str,
) -> None:
    port = _SlowPort()
    handler = HandlerDelegateSkill(dispatch_port=cast(Any, port))
    ceiling = resolve_task_class_execution_budget(
        task_type
    ).task_class_timeout_ceiling_seconds

    started = time.monotonic()
    first, second = await asyncio.gather(
        handler.handle(_request(task_type)), handler.handle(_request(task_type))
    )
    elapsed = time.monotonic() - started

    assert isinstance(first, ModelDelegateSkillCompleted), first.error_message
    assert isinstance(second, ModelDelegateSkillCompleted), second.error_message
    assert port.peak_running == 2
    assert elapsed < ceiling
    assert port.limits == [ceiling, ceiling]
