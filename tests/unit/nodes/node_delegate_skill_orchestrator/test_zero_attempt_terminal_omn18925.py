# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC18: a run with zero attempts ends in a typed terminal.

A port result that states no attempt, with a cause the response model does not
admit beside a zero count, used to fail response validation inside the handler:
the caller read the validation error instead of the run's terminal. The work
record row for a run refused before dispatch named no refusal code.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)

pytestmark = pytest.mark.unit

RUN = UUID("3c0b7a4e-5a2f-4a5e-9a0b-0d5d2a0f8b11")


class _Port:
    def __init__(self, result: dict[str, object]) -> None:
        self._result = result

    async def dispatch(self, **_: object) -> dict[str, object]:
        return dict(self._result)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "cause"),
    [
        ("failed", "provider_error"),
        ("failed", "runtime_shutdown"),
        ("timeout", "timeout"),
        ("failed", None),
    ],
)
async def test_zero_attempt_result_is_a_typed_terminal(
    status: str, cause: str | None
) -> None:
    result: dict[str, object] = {
        "status": status,
        "attempts_count": 0,
        "error_message": "no provider call was made",
    }
    if cause is not None:
        result["terminal_failure_cause"] = cause
    handler = HandlerDelegateSkill(dispatch_port=_Port(result))

    terminal = await handler.handle(
        ModelDelegateSkillRequest(
            prompt="summarize the facts",
            task_type="document",
            source="claude-code",
            correlation_id=uuid4(),
        )
    )

    assert terminal is not None
    assert "validation error" not in terminal.error_message
    assert terminal.terminal_failure_cause is not None
    assert terminal.terminal_failure_cause.value == "refused_before_dispatch"
    assert terminal.attempts_count == 0
    assert terminal.quality_score is None
    if cause is not None:
        assert cause in terminal.error_message


@pytest.mark.asyncio
async def test_boundary_refusal_keeps_its_reason_code() -> None:
    handler = HandlerDelegateSkill(
        dispatch_port=_Port(
            {
                "status": "failed",
                "attempts_count": 0,
                "operational_outcome": "boundary_failure",
                "terminal_failure_reason": "delegation_request_expired",
                "error_message": "delegation request arrived past its bound",
            }
        )
    )

    terminal = await handler.handle(
        ModelDelegateSkillRequest(
            prompt="summarize the facts",
            task_type="document",
            source="claude-code",
            correlation_id=uuid4(),
        )
    )

    assert terminal is not None
    assert terminal.terminal_failure_reason == "delegation_request_expired"


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        (
            {"terminal_failure_reason": "delegation_request_expired"},
            "delegation_request_expired",
        ),
        (
            {"error_message": "prompt_exceeds_size_bound: prompt_bytes=9"},
            "prompt_exceeds_size_bound",
        ),
        ({"error_message": "this text names no code"}, "unreported"),
    ],
)
def test_mirror_row_names_the_refusal_code(
    fields: dict[str, object], code: str
) -> None:
    terminal = ModelDelegateSkillTerminalProjection.from_payload(
        {
            "correlation_id": RUN,
            "task_type": "document",
            "status": "failed",
            "attempts_count": 0,
            "terminal_failure_cause": "refused_before_dispatch",
            **fields,
        }
    )

    cells = HandlerWorkLedgerDelegationMirror().handle(terminal).rows.split(" | ")

    assert f"refusal_code={code}" in cells
    assert "this text" not in " ".join(cells)
