# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856 AC21: a Done write's refusal carries the failing command and output.

The gate's reason is cut at 300 characters; the whole verdict is in a file in
the writer's own state directory, which only someone with pod access can read.
The write's failed terminal now carries that file's failing item.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.models.ticket.model_done_write_decision import (
    ModelDoneWriteDecision,
)
from omnibase_infra.handlers.done_write_receipt_guard import (
    VERDICT_FILE_DIRNAME,
    DoneWriteRefusedError,
)

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteFailed,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)

pytestmark = pytest.mark.unit

_TICKET = "OMN-1"
_COMMAND = "gh api repos/o/r/pulls/1 --jq .merged"
_REASON = "dod_verify did not verify every check"


class _Refusing:
    """Writes the verdict file the gate writes, then refuses as the gate does."""

    def __init__(self, state_dir: Path, output: str) -> None:
        self.state_dir = state_dir
        self.output = output

    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        directory = self.state_dir / VERDICT_FILE_DIRNAME
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        body = {
            "failing_items": [
                {
                    "evidence_id": "dod-merged",
                    "status": "failed",
                    "output_tail": f"{self.output}\nfailing command: {_COMMAND}",
                }
            ]
        }
        (directory / f"{_TICKET}-{stamp}.json").write_text(json.dumps(body))
        raise DoneWriteRefusedError(
            _TICKET, ModelDoneWriteDecision(allowed=False, reason=_REASON)
        )


async def _refuse(state_dir: Path, output: str, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("ONEX_STATE_DIR", str(state_dir))
    handler = HandlerLinearTicketWriteEffect(
        handler_factory=lambda _lane: _Refusing(state_dir, output)
    )
    result = await handler.handle(
        ModelTicketWriteRequest(
            correlation_id=uuid4(),
            operation=EnumTicketOperation.TRANSITION,
            idempotency_key="k",
            requested_by_lane="lane",
            team="Omninode",
            ticket_id=_TICKET,
            state="Done",
        )
    )
    assert isinstance(result, ModelTicketWriteFailed)
    assert result.reason == "done_write_refused"
    return result.terminal_failure_cause


async def test_verifier_tool_set_refusal_keeps_command_and_output_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = "x" * 9000 + " HTTP 404: Not Found"
    cause = await _refuse(tmp_path, output, monkeypatch)
    assert cause.startswith(_REASON)
    assert "dod-merged" in cause
    assert _COMMAND in cause
    assert "HTTP 404: Not Found" in cause
    assert len(cause) <= 4500


async def test_verifier_tool_set_refusal_redacts_a_credential_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = "ghp_" + "a1" * 18
    cause = await _refuse(tmp_path, f"GH_TOKEN was {planted}", monkeypatch)
    assert planted not in cause
    assert "GH_TOKEN was" in cause
