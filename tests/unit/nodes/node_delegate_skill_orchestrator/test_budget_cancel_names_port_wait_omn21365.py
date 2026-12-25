# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run cancelled inside a port that records no stage names the terminal wait.

OMN-21365: the deployed lane injects a dispatch port that records no stage, so
every run the handler budget cancelled there read ``stage=dispatch``, the
default, and named no step that held the budget.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.dispatch_progress import (
    dispatch_stage,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegate_skill,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _SilentPort:
    """Waits on its lane and records no stage, as the injected runtime port does."""

    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class _StagedPort:
    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        with dispatch_stage("publish"):
            await asyncio.Event().wait()
        raise AssertionError("unreachable")


@pytest.fixture(autouse=True)
def _short_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        handler_delegate_skill,
        "resolve_task_class_execution_budget",
        lambda _task_type: SimpleNamespace(
            task_class_timeout_ceiling_seconds=1,
            terminal_delivery_margin_seconds=1,
        ),
    )


@pytest.mark.parametrize(
    ("port", "stage"),
    [(_SilentPort(), "terminal_wait"), (_StagedPort(), "publish")],
    ids=["records-no-stage", "records-its-own-stage"],
)
async def test_budget_cancel_names_the_step_that_held_the_run(
    port: Any, stage: str
) -> None:
    handler = handler_delegate_skill.HandlerDelegateSkill(dispatch_port=port)

    terminal = await asyncio.wait_for(
        handler.handle(
            ModelDelegateSkillRequest(
                prompt="summarize this",
                task_type="summarization",
                source="claude-code",
                correlation_id=uuid4(),
            )
        ),
        timeout=30,
    )

    assert terminal is not None
    assert terminal.status == "timeout"
    assert f"cancelled at stage={stage};" in terminal.error_message
