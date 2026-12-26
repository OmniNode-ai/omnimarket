# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A delegation_events row names who answered, or says no model was reached (OMN-23381).

Each case is one kind of delegation terminal. Its row must name the model, the
backend, the host and the lane that asked, or say that no model was reached.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.models.model_harness_backend_call import (
    ModelHarnessAttemptRecord,
    ModelHarnessBackendCallResult,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_delegation_dispatch import (
    terminal_from_result,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
    ModelProjectionTaskDelegatedEvent,
    _canonical_result_to_task_delegated_payload,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter

pytestmark = pytest.mark.unit

_LANE = "q-gpnamed23381-1935b"
_BASE: dict[str, object] = {"task_type": "research", "tenant_id": "omninode"}


def _rung(**extra: object) -> dict[str, object]:
    return {
        "tier": "local",
        "backend_id": "local-coder",
        "model_id": "model-a",
        "quality_gate_passed": True,
        "host": "lab-host",
        **extra,
    }


def _skill_row(**payload: object) -> dict[str, Any]:
    db = InmemoryDatabaseAdapter()
    terminal = ModelDelegateSkillTerminalProjection.from_payload(
        {**_BASE, "correlation_id": str(uuid4()), "caller_lane": _LANE, **payload}
    )
    HandlerProjectionDelegation().project_delegate_skill_terminal(terminal, db)
    (row,) = db.query("delegation_events")
    return row


def _canonical_row(**payload: object) -> dict[str, Any]:
    db = InmemoryDatabaseAdapter()
    converted = _canonical_result_to_task_delegated_payload(
        {**_BASE, "correlation_id": str(uuid4()), "caller_lane": _LANE, **payload}
    )
    HandlerProjectionDelegation().project(
        ModelProjectionTaskDelegatedEvent.model_validate(converted), db
    )
    (row,) = db.query("delegation_events")
    return row


def _named(row: dict[str, Any]) -> tuple[object, ...]:
    return tuple(row.get(k) for k in ("backend_id", "host", "caller_lane"))


def test_completed_terminal_names_the_accepted_rung() -> None:
    row = _skill_row(status="completed", attempts=[_rung()])
    assert _named(row) == ("local-coder", "lab-host", _LANE)
    assert row["model_name"] == "model-a"


def test_failed_terminal_names_the_deciding_rung() -> None:
    rung = _rung(quality_gate_passed=False, failure_class="model_unavailable")
    row = _skill_row(status="failed", attempts=[rung])
    assert _named(row) == ("local-coder", "lab-host", _LANE)
    assert row["model_name"] == "model-a"


@pytest.mark.parametrize("status", ["failed", "timeout"])
def test_terminal_with_no_rung_says_it_was_not_routed(status: str) -> None:
    row = _skill_row(status=status, attempts=[])
    assert _named(row) == ("not routed", "not routed", _LANE)
    assert str(row["model_name"]).startswith("not routed (")


@pytest.mark.parametrize(
    "exit_cause",
    [
        "not_logged_in",
        "launch_failed",
        "startup_refused",
        "api_key_login_refused",
        "credential_refused",
    ],
)
def test_harness_call_that_reached_no_model_says_so(exit_cause: str) -> None:
    request_id = uuid4()
    attempt = ModelHarnessAttemptRecord(
        request_id=request_id,
        attempt=1,
        harness="claude-glm",
        backend_id="harness-claude-glm-flash",
        tier="cheap_cloud",
        model_name="model-flash",
        accepted=False,
        exit_cause=exit_cause,
        wall_seconds=1.0,
    )
    result = ModelHarnessBackendCallResult(
        request_id=request_id, ok=False, status="rejected", attempts=(attempt,)
    )
    terminal = terminal_from_result(result)
    row = _skill_row(status="failed", attempts=terminal["attempts"])
    assert _named(row) == (
        "harness-claude-glm-flash",
        f"no model reached ({exit_cause})",
        _LANE,
    )


def test_a_harness_failure_that_may_have_reached_a_model_is_not_claimed() -> None:
    rung = _rung(quality_gate_passed=False, failure_class="turn_failed", host=None)
    row = _skill_row(status="failed", attempts=[rung])
    assert row.get("host") is None


def test_canonical_completed_terminal_carries_host_and_lane() -> None:
    row = _canonical_row(
        quality_passed=True,
        model_used="model-a",
        backend_id="local-coder",
        host="lab-host",
    )
    assert _named(row) == ("local-coder", "lab-host", _LANE)
    assert row["model_name"] == "model-a"


def test_canonical_failed_terminal_with_no_model_says_it_was_not_routed() -> None:
    row = _canonical_row(quality_passed=False, failure_reason="refused")
    assert _named(row) == ("not routed", "not routed", _LANE)
    assert str(row["model_name"]).startswith("not routed (")
