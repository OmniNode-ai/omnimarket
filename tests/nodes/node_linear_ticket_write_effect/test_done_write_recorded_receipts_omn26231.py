# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26231: recorded dod_verify receipts feed the Done-write gate unchanged.

Fixtures: ``tests/nodes/node_linear_ticket_write_effect/fixtures/omn26231/``, the
receipts of OMN-17690, OMN-18892 and OMN-18960 from omnibase_core
``tests/fixtures/omn26231/``, trimmed to the type tag, run ids, counts and each
check's status and bindings. Every success-arm receipt declares ``result_model``
``omnimarket.models.model_dod_verify_state.ModelDodVerifyState``, which the gate
before omnibase_core#2351 refused.

Neither caller looks a receipt up by run id: each reads the output of the
verifier run it launched.
"""

from __future__ import annotations

import asyncio
import copy
import json
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_infra.handlers.done_write_receipt_guard import DoneWriteReceiptGuard

from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    ModelCreateTicketResult,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from omnimarket.nodes.node_linear_triage.services.done_write_receipt_gate import (
    DodVerifySubprocessProbe,
)

pytestmark = pytest.mark.unit

_FIXTURES = Path(__file__).parent / "fixtures" / "omn26231"


def _load_receipt(name: str) -> dict[str, object]:
    return json.loads((_FIXTURES / name).read_text(encoding="utf-8"))


_RECEIPT_17690 = _load_receipt("OMN-17690.success-arm.skill-result.json")
_RECEIPT_18892_SUCCESS = _load_receipt("OMN-18892.success-arm.skill-result.json")
_RECEIPT_18892_SKIPPED = _load_receipt(
    "OMN-18892.skipped-check.summary-arm.skill-result.json"
)
_RECEIPT_18960 = _load_receipt("OMN-18960.success-arm.skill-result.json")


def _checks_from_receipt(receipt: dict[str, object]) -> list[dict[str, object]]:
    """Extract checks list from a receipt, handling both success-arm and summary-arm shapes."""
    result = receipt["result"]
    if isinstance(result, dict) and "checks" in result:
        return result["checks"]
    # For summary-arm: locate the dict containing "checks" under result
    for value in result.values():
        if isinstance(value, dict) and "checks" in value:
            return value["checks"]
    raise ValueError(
        f"No checks found in receipt for {receipt.get('run_id', 'unknown')}"
    )


def _build_description_from_receipt(receipt: dict[str, object]) -> str:
    """Build acceptance description from the receipt's own checks."""
    checks = _checks_from_receipt(receipt)
    verified_labels: set[str] = set()
    for check in checks:
        if check.get("status") == "verified":
            for ac in check.get("binds_ac", []):
                verified_labels.add(ac)

    # Sort numerically by the number in ACn
    sorted_labels = sorted(verified_labels, key=lambda x: int(x.replace("AC", "")))

    lines = ["## Acceptance Criteria"]
    for label in sorted_labels:
        lines.append(f"- **{label}**: The behaviour named by {label} holds.")
    return "\n".join(lines) + "\n"


def _done_request(ticket_id: str) -> ModelTicketWriteRequest:
    return ModelTicketWriteRequest.model_validate(
        {
            "operation": "transition",
            "ticket_id": ticket_id,
            "state": "Done",
            "correlation_id": str(uuid4()),
            "requested_by_lane": "lane-a",
            "requested_by_run": "run-a",
            "idempotency_key": f"done-{ticket_id}",
        }
    )


class _Core:
    """The ticket handler's Done path: the real guard, then the write."""

    def __init__(
        self, guard: DoneWriteReceiptGuard, ticket_id: str, description: str
    ) -> None:
        self._guard = guard
        self._ticket_id = ticket_id
        self._description = description
        self.wrote = False

    def handle(self, command: object) -> ModelCreateTicketResult:
        asyncio.run(
            self._guard.enforce(
                ticket_id=self._ticket_id, description=self._description
            )
        )
        self.wrote = True
        return ModelCreateTicketResult(
            operation="transition", status="transitioned", ticket_id=self._ticket_id
        )


def _guard_from_receipt(receipt: dict[str, object]) -> DoneWriteReceiptGuard:
    """Create a guard whose run_dod_verify returns the given receipt."""

    async def run(
        ticket_id: str, cwd: str, timeout: float
    ) -> tuple[dict[str, object] | None, int, str]:
        return receipt, receipt["exit_code"], ""

    return DoneWriteReceiptGuard(run_dod_verify=run)


# Test 1: parametrized over the three success-arm receipts
@pytest.mark.parametrize(
    ("receipt_name", "ticket_id", "expected_check_count"),
    [
        ("OMN-17690.success-arm.skill-result.json", "OMN-17690", 11),
        ("OMN-18892.success-arm.skill-result.json", "OMN-18892", 9),
        ("OMN-18960.success-arm.skill-result.json", "OMN-18960", 8),
    ],
)
async def test_success_arm_receipts_allow_done_write(
    receipt_name: str, ticket_id: str, expected_check_count: int
):
    """Recorded success-arm receipts with correct check counts allow Done write."""
    receipt = _load_receipt(receipt_name)
    checks = _checks_from_receipt(receipt)
    assert len(checks) == expected_check_count

    description = _build_description_from_receipt(receipt)
    guard = _guard_from_receipt(receipt)
    core = _Core(guard, ticket_id, description)
    handler = HandlerLinearTicketWriteEffect(handler_factory=lambda _: core)
    result = await handler.handle(_done_request(ticket_id))

    assert result.outcome == "completed"
    assert core.wrote is True


# Test 2: guard uses the receipt of the run it just made
async def test_guard_uses_receipt_of_current_run():
    """First decide() with skipped-check receipt is refused; second with success-arm is allowed."""
    call_count = 0

    async def run(
        ticket_id: str, cwd: str, timeout: float
    ) -> tuple[dict[str, object] | None, int, str]:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            # First call: return skipped-check summary-arm receipt
            return _RECEIPT_18892_SKIPPED, _RECEIPT_18892_SKIPPED["exit_code"], ""
        # Second call: return success-arm receipt
        return _RECEIPT_18892_SUCCESS, _RECEIPT_18892_SUCCESS["exit_code"], ""

    assert _RECEIPT_18892_SKIPPED["run_id"] != _RECEIPT_18892_SUCCESS["run_id"]
    guard = DoneWriteReceiptGuard(run_dod_verify=run)
    description = _build_description_from_receipt(_RECEIPT_18892_SUCCESS)

    # First decide() should be refused
    decision1 = await guard.decide(ticket_id="OMN-18892", description=description)
    assert decision1.allowed is False
    assert "total_checks=9, verified_count=8" in decision1.reason

    # Second decide() on the same guard should be allowed
    decision2 = await guard.decide(ticket_id="OMN-18892", description=description)
    assert decision2.allowed is True


# Test 3: parametrized over the three success-arm receipts with first check failed
@pytest.mark.parametrize(
    ("receipt_name", "ticket_id"),
    [
        ("OMN-17690.success-arm.skill-result.json", "OMN-17690"),
        ("OMN-18892.success-arm.skill-result.json", "OMN-18892"),
        ("OMN-18960.success-arm.skill-result.json", "OMN-18960"),
    ],
)
async def test_failed_first_check_refuses_done_write(receipt_name: str, ticket_id: str):
    """Deep-copy receipt, set first check to failed, adjust counts; write is refused."""
    receipt = copy.deepcopy(_load_receipt(receipt_name))
    result = receipt["result"]

    # Built from the recorded receipt, so the failed check's criterion stays listed
    description = _build_description_from_receipt(receipt)

    # Modify the first check
    checks = result["checks"]
    original_verified = result["verified_count"]
    checks[0]["status"] = "failed"
    result["verified_count"] = original_verified - 1
    result["failed_count"] = 1
    result["status"] = "failed"

    guard = _guard_from_receipt(receipt)
    core = _Core(guard, ticket_id, description)
    handler = HandlerLinearTicketWriteEffect(handler_factory=lambda _: core)
    write_result = await handler.handle(_done_request(ticket_id))

    assert write_result.reason == "done_write_refused"
    assert "failed_count=1" in write_result.terminal_failure_cause
    assert core.wrote is False


# Test 4: triage caller with monkeypatched subprocess.run
@pytest.mark.parametrize(
    ("receipt_name", "ticket_id"),
    [
        ("OMN-18892.success-arm.skill-result.json", "OMN-18892"),
        ("OMN-18960.success-arm.skill-result.json", "OMN-18960"),
    ],
)
async def test_triage_caller_reads_verdict_from_subprocess(
    receipt_name: str, ticket_id: str, monkeypatch: pytest.MonkeyPatch
):
    """DodVerifySubprocessProbe reads verdict from monkeypatched subprocess.run."""
    receipt = _load_receipt(receipt_name)
    result = receipt["result"]
    expected_total = result["total_checks"]
    expected_verified = result["verified_count"]

    # The stdout should be the raw fixture text (the receipt JSON)
    raw_fixture_text = (_FIXTURES / receipt_name).read_text(encoding="utf-8")

    def mock_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=raw_fixture_text,
            stderr="",
        )

    monkeypatch.setattr(
        "omnimarket.nodes.node_linear_triage.services.done_write_receipt_gate.subprocess.run",
        mock_run,
    )

    probe = DodVerifySubprocessProbe(timeout_seconds=1.0)
    verdict, reason = probe.verdict_for(ticket_id=ticket_id)

    assert verdict is not None, f"Expected verdict but got None with reason: {reason}"
    assert verdict["total_checks"] == expected_total
    assert verdict["verified_count"] == expected_verified
