# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed harness call's terminal names why it failed (OMN-26219).

Receipts showed ``[REDACTED - potentially sensitive data]`` as every failed pinned call's
error: the runner detail holds credential words, ``sanitize_error_string`` blanks it, and the
typed per-attempt ``exit_cause`` was dropped. Exemplar:
tests/unit/delegation/test_harness_execute_producer_omn26220.py.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from omnibase_infra.utils import sanitize_error_string

from omnimarket.models.model_harness_backend_call import (
    ModelHarnessAttemptRecord,
    ModelHarnessBackendCallResult,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_delegation_dispatch import (
    terminal_from_result,
)

pytestmark = pytest.mark.unit


def _failed(detail: str) -> ModelHarnessBackendCallResult:
    request_id = uuid4()
    attempt = ModelHarnessAttemptRecord(
        request_id=request_id,
        attempt=1,
        tier="harness",
        backend_id="harness-claude-glm-flash",
        harness="claude",
        wall_seconds=0.4,
        exit_cause="not_logged_in",
        accepted=False,
        cost_usd=Decimal("0"),
    )
    return ModelHarnessBackendCallResult(
        request_id=request_id,
        status="rejected",
        ok=False,
        backend_id="harness-claude-glm-flash",
        attempts=(attempt,),
        detail=detail,
    )


def test_failed_terminal_carries_the_attempt_exit_cause() -> None:
    terminal = terminal_from_result(_failed("no usable Claude credential"))
    attempts = terminal["attempts"]
    assert isinstance(attempts, list)
    classes = [a["failure_class"] for a in attempts if isinstance(a, dict)]
    assert classes == ["not_logged_in"]
    assert terminal["attempts_count"] == 1


def test_failed_error_message_survives_sanitizing() -> None:
    terminal = terminal_from_result(_failed("no usable Claude credential"))
    message = str(terminal["error_message"])
    assert "not_logged_in" in message
    assert sanitize_error_string(message) == message
