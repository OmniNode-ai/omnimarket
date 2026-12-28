# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23108 AC6: declared output bounds that no answer can meet are refused at the door, before any model call."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, cast

import pytest
from omnibase_core.models.delegation.wire import EnumDelegationTerminalFailureCause

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
    ProtocolDelegationDispatchPort,
)

pytestmark = pytest.mark.unit


class _CountingPort:
    def __init__(self) -> None:
        self.calls = 0

    async def dispatch(self, **_kwargs: object) -> dict[str, object]:
        self.calls += 1
        raise RuntimeError("dispatched")


def _object(schema: dict[str, Any], *, required: bool = True) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"n": schema},
        "required": ["n"] if required else [],
    }


def _send(contract: dict[str, Any]) -> tuple[Any, _CountingPort]:
    port = _CountingPort()
    request = ModelDelegateSkillRequest(
        prompt="Count the files.",
        task_type="document",
        source="claude-code",
        correlation_id=uuid.uuid4(),
        response_contract=contract,
    )
    handler = HandlerDelegateSkill(
        dispatch_port=cast(ProtocolDelegationDispatchPort, port)
    )
    return asyncio.run(handler.handle(request)), port


@pytest.mark.parametrize(
    "contract",
    [
        _object({"type": "integer", "minimum": 5, "maximum": 4}),
        _object({"type": "number", "exclusiveMinimum": 4, "maximum": 4}),
        _object({"type": "integer", "minimum": 4, "exclusiveMaximum": 4}),
        _object({"type": "string", "minLength": 5, "maxLength": 4}),
        _object({"type": "array", "minItems": 2, "maxItems": 1}),
        _object({"type": "object", "minProperties": 2, "maxProperties": 1}),
        _object(
            {
                "type": "array",
                "minItems": 1,
                "items": {"type": "integer", "minimum": 5, "maximum": 4},
            }
        ),
        {"allOf": [_object({"type": "integer", "minimum": 5, "maximum": 4})]},
    ],
)
def test_bounds_no_answer_can_meet_are_refused_before_any_model_call(
    contract: dict[str, Any],
) -> None:
    terminal, port = _send(contract)
    assert port.calls == 0
    assert terminal.status == "failed"
    assert terminal.attempts_count == 0
    assert (
        terminal.terminal_failure_cause
        is EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
    )
    assert terminal.error_message.startswith("output_bounds_no_answer_can_meet: ")


@pytest.mark.parametrize(
    "contract",
    [
        _object({"type": "integer", "minimum": 4, "maximum": 4}),
        # An optional property can be left out, so some answer meets the contract.
        _object({"type": "integer", "minimum": 5, "maximum": 4}, required=False),
        # A numeric bound says nothing about a value that is not a number.
        _object({"minimum": 5, "maximum": 4}),
        _object({"type": ["integer", "null"], "minimum": 5, "maximum": 4}),
        _object(
            {"type": "array", "items": {"type": "integer", "minimum": 5, "maximum": 4}}
        ),
    ],
)
def test_bounds_some_answer_can_meet_are_dispatched(contract: dict[str, Any]) -> None:
    _terminal, port = _send(contract)
    assert port.calls >= 1
