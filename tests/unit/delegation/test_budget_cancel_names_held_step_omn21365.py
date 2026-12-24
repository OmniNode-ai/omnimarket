# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A budget-cancelled run names the step that held it, not the default stage.

OMN-21365: the dispatch port the deployed runtime injects records no stage, so
every run it held was reported at ``stage=dispatch``. Sampled lab runs had been
routed and were still waiting for the delegation terminal when the budget ended.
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
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_pin_dispatch import (
    HarnessPinDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    RuntimeDelegationDispatchPort,
)

pytestmark = pytest.mark.unit


class _SilentPort:
    """Never returns and records no stage, like the port the runtime injects."""

    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class _SilentBus:
    async def publish(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def subscribe(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class _SilentBusPort(_SilentPort):
    """The injected port carries a bus, so the handler wraps it for harness pins."""

    def __init__(self) -> None:
        self._event_bus = _SilentBus()


class _StageRecordingPort(_SilentPort):
    records_dispatch_stages = True


class _InferencePort:
    records_dispatch_stages = True

    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        with dispatch_stage("inference"):
            await asyncio.Event().wait()
        raise AssertionError("unreachable")


async def _cancelled_message(monkeypatch: pytest.MonkeyPatch, port: object) -> str:
    monkeypatch.setattr(
        handler_delegate_skill,
        "resolve_task_class_execution_budget",
        lambda _task_type: SimpleNamespace(
            task_class_timeout_ceiling_seconds=1,
            terminal_delivery_margin_seconds=1,
        ),
    )
    handler = HandlerDelegateSkill(dispatch_port=port)  # type: ignore[arg-type]
    request = ModelDelegateSkillRequest(
        prompt="summarize this",
        task_type="summarization",
        source="claude-code",
        correlation_id=uuid4(),
    )
    terminal = await asyncio.wait_for(handler.handle(request), timeout=15.0)
    assert terminal is not None
    assert terminal.status == "timeout"
    return str(terminal.error_message)


@pytest.mark.asyncio
@pytest.mark.parametrize("port_class", [_SilentPort, _SilentBusPort])
async def test_a_port_that_records_no_stage_is_named_as_the_terminal_wait(
    monkeypatch: pytest.MonkeyPatch, port_class: type[_SilentPort]
) -> None:
    message = await _cancelled_message(monkeypatch, port_class())

    assert "cancelled at stage=terminal_wait" in message
    assert "stage=dispatch" not in message


@pytest.mark.asyncio
async def test_a_port_that_records_its_stages_is_not_relabelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "stage=dispatch" in await _cancelled_message(
        monkeypatch, _StageRecordingPort()
    )
    assert "stage=inference" in await _cancelled_message(monkeypatch, _InferencePort())


def test_the_ports_of_this_package_declare_that_they_record_stages() -> None:
    assert LocalDelegationDispatchPort.records_dispatch_stages is True
    assert RuntimeDelegationDispatchPort.records_dispatch_stages is True
    wrapped_silent = HarnessPinDispatchPort(
        inner=_SilentBusPort(), event_bus=_SilentBus()
    )
    wrapped_recording = HarnessPinDispatchPort(
        inner=_StageRecordingPort(), event_bus=_SilentBus()
    )
    assert wrapped_silent.records_dispatch_stages is False
    assert wrapped_recording.records_dispatch_stages is True
