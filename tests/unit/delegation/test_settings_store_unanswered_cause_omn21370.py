# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21370: a settings store that did not answer is never ``provider_error``."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.models.delegation.wire import EnumDelegationTerminalFailureCause

from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
    ModelDelegateSkillFailed,
    resolve_terminal_failure_cause,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)

pytestmark = pytest.mark.unit

_MESSAGE = (
    "node_delegation_code_budget_compute: the settings store did not answer "
    "(ConnectionError)"
)


class _StoreUnanswered:
    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        raise NodeOverlayStoreUnansweredError(_MESSAGE)


async def test_unanswered_store_before_routing_is_a_typed_refusal() -> None:
    response = await HandlerDelegateSkill(dispatch_port=_StoreUnanswered()).handle(
        ModelDelegateSkillRequest(
            prompt="write a test",
            task_type="code_generation",
            source="claude-code",
            correlation_id=uuid4(),
        )
    )

    assert isinstance(response, ModelDelegateSkillFailed)
    assert (
        response.terminal_failure_cause
        is EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
    )
    assert response.terminal_failure_reason == "settings_store_unanswered"
    assert response.attempts_count == 0
    assert response.error_message == _MESSAGE


@pytest.mark.parametrize(
    "message",
    [
        _MESSAGE,
        "overlay: the declared settings store did not answer; it could not be built",
    ],
)
def test_unanswered_store_text_is_never_provider_error(message: str) -> None:
    assert (
        resolve_terminal_failure_cause((), error_message=message)
        is EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
    )


def test_unanswered_store_after_a_dispatched_rung_names_no_cause() -> None:
    attempt = ModelDelegateSkillAttemptRecord.model_construct(
        quality_gate_passed=False,
        error_message="",
        failure_class=None,
        acceptance_decision=None,
        acceptance_reason=None,
    )

    assert resolve_terminal_failure_cause((attempt,), error_message=_MESSAGE) is None
