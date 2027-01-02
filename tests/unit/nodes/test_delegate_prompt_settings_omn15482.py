# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A delegation request's prompt settings reach the model call or are refused by name (OMN-15482).

A harness call carries a task and nothing else: ``ModelHarnessBackendCallRequest`` has no
``system_prompt``, ``temperature`` or ``response_format``. A request that carries one and is
pinned to such a backend is refused, naming the setting, whichever dispatch port would have run it.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import uuid4

import pytest

from omnimarket.handlers.routing.claude_api_credits import claude_backend_first
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
    ProtocolDelegationDispatchPort,
)
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID
from tests.unit.delegation.harness_support_omn26219 import load_overlay
from tests.unit.delegation.test_claude_api_bus_route_omn27099 import (
    BACKEND,
    CREDITS,
    OVERLAY,
)
from tests.unit.delegation.test_harness_execute_producer_omn26220 import (
    HARNESS_BACKEND,
    HARNESS_COMMAND_TOPIC,
    LAB_BACKEND,
    LoopbackBus,
    accepted,
)

pytestmark = pytest.mark.unit

SETTINGS: list[tuple[str, object]] = [
    ("response_format", {"type": "json_object"}),
    ("system_prompt", "Answer in one word."),
    ("temperature", 0.0),
]


class _InjectedPort:
    """A runtime-injected port that records every call it gets."""

    def __init__(self, bus: object | None = None) -> None:
        self._event_bus = bus
        self.calls: list[dict[str, Any]] = []

    async def dispatch(self, **kwargs: Any) -> dict[str, object]:
        self.calls.append(kwargs)
        return {
            "status": "completed",
            "content": "generic path answer",
            "model_name": "lab-model",
            "provider": LAB_BACKEND,
            "quality_gate_passed": True,
        }


def _request(backend_id: str, **settings: object) -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest.model_validate(
        {
            "prompt": "Summarize the facts.",
            "task_type": "document",
            "source": "claude-code",
            "correlation_id": str(uuid4()),
            "tenant_id": "omninode",
            "backend_id": backend_id,
            **settings,
        }
    )


def _handler(port: _InjectedPort, bus: LoopbackBus) -> HandlerDelegateSkill:
    return HandlerDelegateSkill(
        cast(Any, bus),
        dispatch_port=cast(ProtocolDelegationDispatchPort, port),
        harness_overlay=load_overlay(),
    )


@pytest.mark.parametrize(("name", "value"), SETTINGS)
async def test_delegation_request_keeps_response_format_or_is_refused_by_the_handler(
    name: str, value: object
) -> None:
    bus = LoopbackBus(accepted)
    port = _InjectedPort()

    terminal = await _handler(port, bus).handle(
        _request(HARNESS_BACKEND, **{name: value})
    )

    assert bus.published == []
    assert port.calls == []
    assert terminal.status == "failed"
    assert terminal.terminal_failure_reason == "dispatch_option_unsupported"
    assert name in terminal.error_message


async def test_delegation_request_keeps_response_format_on_the_ordinary_route() -> None:
    bus = LoopbackBus(accepted)
    port = _InjectedPort()

    await _handler(port, bus).handle(
        _request(LAB_BACKEND, response_format={"type": "json_object"})
    )

    assert [c["response_format"] for c in port.calls] == [{"type": "json_object"}]


async def test_delegation_request_keeps_response_format_control_no_setting() -> None:
    bus = LoopbackBus(accepted)

    terminal = await _handler(_InjectedPort(), bus).handle(_request(HARNESS_BACKEND))

    assert [topic for topic, _ in bus.published] == [HARNESS_COMMAND_TOPIC]
    assert terminal.status == "completed"


@pytest.mark.parametrize(("name", "value"), SETTINGS)
async def test_delegation_request_keeps_response_format_on_the_handler_own_port(
    name: str, value: object
) -> None:
    """No port injected: the handler picks its own, and the refusal still comes first."""
    bus = LoopbackBus(accepted)
    handler = HandlerDelegateSkill(cast(Any, bus), harness_overlay=load_overlay())

    # wait=False: without the refusal the run publishes and returns, so this fails at once.
    terminal = await handler.handle(
        _request(HARNESS_BACKEND, wait=False, **{name: value})
    )

    assert bus.published == []
    assert terminal.terminal_failure_reason == "dispatch_option_unsupported"
    assert name in terminal.error_message


@pytest.mark.parametrize(("name", "value"), [*SETTINGS, ("system_prompt", "")])
def test_delegation_request_keeps_response_format_off_the_claude_first_route(
    name: str, value: object
) -> None:
    """A temperature of 0.0 is a setting: the request stays on the route that sends it."""
    dispatch: dict[str, object] = {
        "prompt": "Review this invented change.",
        "task_type": "code_review",
        "tenant_id": str(HOUSE_TENANT_UUID),
        "wait": True,
    }

    assert claude_backend_first(dispatch, OVERLAY, lambda: CREDITS) == BACKEND
    assert (
        claude_backend_first({**dispatch, name: value}, OVERLAY, lambda: CREDITS)
        is None
    )
