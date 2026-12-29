# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A start record that spends its budget returns a verdict inside it (OMN-27905).

On the dev runtime every ``dod-verify-start`` record of OMN-17427 was cancelled at the 600 s
dispatch deadline. The readings of one such job on 2026-12-29: about 153 s before the first
contract is resolved, checks until the 540 s start budget is spent, then about 59 s with no log
line while the durable gate and the second ticket read run outside the budget. Four of its checks
are also refused because one product clone reads dirty.

A verdict with a check deferred for budget cannot pass, so the handler runs neither the gate nor
the second read, records the gate's checks as deferred, and the verdict is kept for the covered
window whatever else could not be evaluated.

The record payload and the start budget are the recorded ones in the fixture. The clock is a fake
one that the collector advances by the readings above; the deferral itself is written by the real
per-item runner of the collector.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.enums.enum_check_proof_class import EnumCheckProofClass
from omnimarket.enums.enum_dod_criterion_verdict import EnumDodCriterionVerdict
from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.enums.enum_dod_verify_unresolved_cause import (
    EnumDodVerifyUnresolvedCause,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    DURABLE_GATE_VERDICT_CHECKS,
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_acceptance_summary import (
    ModelDodAcceptanceSummary,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    EnumEvidenceUnverifiableCause,
    ModelDodVerifyState,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.models.model_durable_evidence_gate import (
    ModelDurableEvidenceGateRun,
    ModelDurableEvidenceGateRunCommand,
)
from omnimarket.nodes.node_dod_verify.services import covered_verdicts
from omnimarket.nodes.node_dod_verify.services import (
    dispatch_budget as budget_module,
)
from omnimarket.nodes.node_dod_verify.services.covered_verdicts import (
    COVERED_WINDOW_ENV,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    DISPATCH_BUDGET_MARKER,
    START_BUDGET_ENV,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

_FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "omn27905_dod_verify_start_omn17427_recorded_2026_12_18.json"
)
_RECORDED: dict[str, Any] = json.loads(_FIXTURE.read_text(encoding="utf-8"))
_PAYLOAD: dict[str, str] = _RECORDED["record_payload"]
_BUDGET_S: float = _RECORDED["declared_start_budget_seconds"]
_CONTRACT_RESOLUTION_S = 153.0
_AFTER_CHECKS_S = 59.0
_DIRTY_CLONE_REFUSALS = 4


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


class _Run:
    """What one test's collectors did, shared across the records it sends."""

    def __init__(self, clock: _Clock, *, defer: bool, ran_status: str) -> None:
        self.clock = clock
        self.defer = defer
        self.ran_status = EnumEvidenceCheckStatus(ran_status)
        self.collections = 0
        self.after_checks: list[str] = []


def _item(item_id: str) -> dict[str, Any]:
    return {
        "id": item_id,
        "description": item_id,
        "checks": [{"check_type": "command", "command": "true"}],
    }


def _dirty_clone_refusal(n: int) -> ModelEvidenceCheckResult:
    return ModelEvidenceCheckResult(
        evidence_id=f"dod-dirty-{n}",
        description="a check whose product clone reads dirty",
        status=EnumEvidenceCheckStatus.SKIPPED,
        unverifiable_cause=EnumEvidenceUnverifiableCause.PRODUCT_CLONE_FRESHNESS_UNKNOWN,
        message="product clone is dirty",
    )


class _Collector(EvidenceCollector):
    """Spends the recorded times; the checks run through the real per-item runner."""

    def __init__(self, run: _Run) -> None:
        super().__init__()
        self._run = run

    def collect(
        self,
        ticket_id: str,
        contract_path: str | None = None,
        execution_audience: EnumDodVerifyExecutionAudience = (
            EnumDodVerifyExecutionAudience.HOSTED
        ),
        full_contract_path: str | None = None,
    ) -> list[ModelEvidenceCheckResult]:
        run = self._run
        run.collections += 1
        started = run.clock.now
        self._durable_gate_inputs = ModelDurableEvidenceGateRunCommand(
            ticket_id=ticket_id, contract={"ticket_id": ticket_id}
        )
        self.acceptance_summary = ModelDodAcceptanceSummary(declared_criteria=("AC1",))
        run.clock.now += _CONTRACT_RESOLUTION_S
        ran = self._check_evidence_item(_item("dod-ran"), ticket_id).model_copy(
            update={
                "status": run.ran_status,
                "proof_class": EnumCheckProofClass.BEHAVIOR,
                "binds_ac": ("AC1",),
            }
        )
        results = [
            ran,
            *(_dirty_clone_refusal(n) for n in range(_DIRTY_CLONE_REFUSALS)),
        ]
        if run.defer:
            run.clock.now = started + _BUDGET_S - 0.5
            results.append(self._check_evidence_item(_item("dod-deferred"), ticket_id))
        return results

    def run_durable_gate(self) -> ModelDurableEvidenceGateRun | None:
        self._run.after_checks.append("durable_gate")
        self._run.clock.now += _AFTER_CHECKS_S
        return None

    def finish_criteria_check(self) -> None:
        self._run.after_checks.append("second_ticket_read")


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    monkeypatch.delenv("DOD_VERIFY_CHECK_TIMEOUT_S", raising=False)
    monkeypatch.setenv(START_BUDGET_ENV, str(_BUDGET_S))
    monkeypatch.setenv(COVERED_WINDOW_ENV, "900")
    covered_verdicts.clear()
    yield
    covered_verdicts.clear()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(
        budget_module, "time", SimpleNamespace(monotonic=fake.monotonic)
    )
    return fake


def _handle(run: _Run, **overrides: str) -> ModelDodVerifyState:
    class _Handler(HandlerDodVerify):
        def _make_collector(self) -> EvidenceCollector:
            return _Collector(run)

    command = ModelDodVerifyStartCommand.model_validate({**_PAYLOAD, **overrides})
    return _Handler()._handle_typed(command)


def _gate_checks(state: ModelDodVerifyState) -> list[ModelEvidenceCheckResult]:
    return [c for c in state.checks if c.evidence_id.startswith("durable_gate::")]


def test_the_recorded_record_returns_inside_the_declared_start_budget(
    clock: _Clock,
) -> None:
    run = _Run(clock, defer=True, ran_status="verified")

    state = _handle(run)

    assert clock.now <= _BUDGET_S, f"returned after {clock.now:g}s of {_BUDGET_S:g}s"
    assert run.after_checks == []
    assert state.unresolved_cause is (
        EnumDodVerifyUnresolvedCause.DISPATCH_BUDGET_EXHAUSTED
    )


def test_the_gate_checks_are_recorded_as_deferred_for_budget(clock: _Clock) -> None:
    state = _handle(_Run(clock, defer=True, ran_status="verified"))

    gate = _gate_checks(state)
    assert [c.evidence_id for c in gate] == [
        f"durable_gate::{check.value}" for check in DURABLE_GATE_VERDICT_CHECKS
    ]
    for check in gate:
        assert check.status is EnumEvidenceCheckStatus.SKIPPED
        assert check.unverifiable_cause is (
            EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED
        )
        assert (check.message or "").startswith(DISPATCH_BUDGET_MARKER)
    assert state.budget_checks_not_run == len(DURABLE_GATE_VERDICT_CHECKS) + 1


def test_no_criterion_reads_verified_without_the_second_ticket_read(
    clock: _Clock,
) -> None:
    state = _handle(_Run(clock, defer=True, ran_status="verified"))

    assert [r.verdict for r in state.criterion_results] == [
        EnumDodCriterionVerdict.UNPROVEN
    ]


@pytest.mark.parametrize(
    ("ran_status", "expected"),
    [
        ("verified", EnumDodVerifyStatus.UNRESOLVED),
        ("failed", EnumDodVerifyStatus.FAILED),
    ],
)
def test_a_repeat_is_answered_from_the_kept_verdict_and_never_passes(
    clock: _Clock, ran_status: str, expected: EnumDodVerifyStatus
) -> None:
    run = _Run(clock, defer=True, ran_status=ran_status)
    first = _handle(run)
    before_repeat = clock.now

    repeat = _handle(run, correlation_id="00000000-0000-4000-8000-000000027905")

    assert run.collections == 1
    assert clock.now == before_repeat
    assert first.status is repeat.status is expected
    assert repeat.checks == first.checks
    assert str(repeat.correlation_id) == "00000000-0000-4000-8000-000000027905"


def test_a_run_with_nothing_deferred_still_runs_the_gate_and_is_not_kept(
    clock: _Clock,
) -> None:
    """Control: the dirty clone alone keeps the old behaviour."""
    run = _Run(clock, defer=False, ran_status="verified")

    _handle(run)
    _handle(run)

    assert run.collections == 2
    assert run.after_checks == ["durable_gate", "second_ticket_read"] * 2


def test_a_deferred_disposition_record_does_not_skip_the_gate(clock: _Clock) -> None:
    """A disposition record deferred for budget does not skip the gate."""

    class _DispositionCollector(_Collector):
        def collect(
            self,
            ticket_id: str,
            contract_path: str | None = None,
            execution_audience: EnumDodVerifyExecutionAudience = (
                EnumDodVerifyExecutionAudience.HOSTED
            ),
            full_contract_path: str | None = None,
        ) -> list[ModelEvidenceCheckResult]:
            return [
                *super().collect(
                    ticket_id,
                    contract_path=contract_path,
                    execution_audience=execution_audience,
                    full_contract_path=full_contract_path,
                ),
                ModelEvidenceCheckResult(
                    evidence_id="dod-disposition",
                    description="a disposition record",
                    status=EnumEvidenceCheckStatus.SKIPPED,
                    unverifiable_cause=EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED,
                    message=f"{DISPATCH_BUDGET_MARKER} the budget was spent",
                    is_disposition=True,
                ),
            ]

    run = _Run(clock, defer=False, ran_status="verified")

    class _Handler(HandlerDodVerify):
        def _make_collector(self) -> EvidenceCollector:
            return _DispositionCollector(run)

    state = _Handler()._handle_typed(
        ModelDodVerifyStartCommand.model_validate(_PAYLOAD)
    )

    assert run.after_checks == ["durable_gate", "second_ticket_read"]
    assert _gate_checks(state) == []
