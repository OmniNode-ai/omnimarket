# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A duplicate dod-verify-start record is answered from the first verdict of its ticket (OMN-27919).

Measured on the dev broker on 2026-12-18: one dod-verify-start record is emitted per completed
delegation run, so one ticket is verified again and again. Of 752 pending records, 151 were for
OMN-17427, 101 for OMN-24239 and 90 for OMN-21288, and the topic held 7,881 records. The recorded
mix (ticket and count) is in the fixture. Each record re-ran the same contract load and evidence
checks, so the group committed no faster than one verification per record.

The fix: with ``DOD_VERIFY_COVERED_WINDOW_S`` declared, a hosted start command whose ticket
and contract were verified to a decided verdict inside the window is answered with that verdict,
under its own correlation_id and delegation_correlation_id, and collects no evidence.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.enums.enum_dod_verify_unresolved_cause import (
    EnumDodVerifyUnresolvedCause,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_covered_settings import (
    ModelDodVerifyCoveredSettings,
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
from omnimarket.nodes.node_dod_verify.services import covered_verdicts
from omnimarket.nodes.node_dod_verify.services.covered_verdicts import (
    COVERED_WINDOW_ENV,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    DISPATCH_BUDGET_MARKER,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_undeclared_read_check_compute.handlers.handler_undeclared_read_check import (
    contract_declares,
)

pytestmark = pytest.mark.unit

_FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "omn27919_dod_verify_start_pending_mix_recorded_2026_12_18.json"
)
_RECORDED: dict[str, Any] = json.loads(_FIXTURE.read_text(encoding="utf-8"))
_PENDING: dict[str, int] = _RECORDED["pending_records_per_ticket"]
_WINDOW_S = 900.0


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Collector(EvidenceCollector):
    """Counts collections; returns the result the test set."""

    result: ModelEvidenceCheckResult
    collected: list[str] = []

    def collect(
        self,
        ticket_id: str,
        contract_path: str | None = None,
        execution_audience: EnumDodVerifyExecutionAudience = (
            EnumDodVerifyExecutionAudience.HOSTED
        ),
    ) -> list[ModelEvidenceCheckResult]:
        type(self).collected.append(ticket_id)
        return [type(self).result]


def _decided() -> ModelEvidenceCheckResult:
    return ModelEvidenceCheckResult(
        evidence_id="dod-1",
        description="a decided check",
        status=EnumEvidenceCheckStatus.FAILED,
        message="exit 1",
    )


def _unverifiable() -> ModelEvidenceCheckResult:
    return ModelEvidenceCheckResult(
        evidence_id="dod-1",
        description="a check that never reached a verdict",
        status=EnumEvidenceCheckStatus.SKIPPED,
        message="check budget spent",
        unverifiable_cause=EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED,
    )


class _Handler(HandlerDodVerify):
    def _make_collector(self) -> EvidenceCollector:
        return _Collector()


def _command(
    ticket: str,
    *,
    delegation: UUID | None = None,
    audience: EnumDodVerifyExecutionAudience = EnumDodVerifyExecutionAudience.HOSTED,
    dry_run: bool = False,
) -> ModelDodVerifyStartCommand:
    return ModelDodVerifyStartCommand(
        ticket_id=ticket,
        execution_audience=audience,
        delegation_correlation_id=delegation or uuid4(),
        dry_run=dry_run,
    )


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(covered_verdicts, "_now", fake)
    return fake


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    monkeypatch.setenv(COVERED_WINDOW_ENV, str(_WINDOW_S))
    covered_verdicts.clear()
    _Collector.collected = []
    _Collector.result = _decided()


def _run(command: ModelDodVerifyStartCommand) -> ModelDodVerifyState:
    return _Handler()._handle_typed(command)


def test_recorded_pending_mix_collects_once_per_ticket() -> None:
    total = 0
    for ticket, count in _PENDING.items():
        for _ in range(count):
            _run(_command(ticket))
            total += 1

    assert total == sum(_PENDING.values())
    assert sorted(_Collector.collected) == sorted(_PENDING), (
        f"{len(_Collector.collected)} collections for {total} records of "
        f"{len(_PENDING)} tickets"
    )


def test_duplicate_keeps_its_own_ids_and_the_first_verdict() -> None:
    first_delegation, second_delegation = uuid4(), uuid4()
    first = _run(_command("OMN-17427", delegation=first_delegation))
    second_command = _command("OMN-17427", delegation=second_delegation)

    second = _run(second_command)

    assert second.status is first.status is EnumDodVerifyStatus.FAILED
    assert second.checks == first.checks
    assert second.correlation_id == second_command.correlation_id
    assert second.correlation_id != first.correlation_id
    assert second.delegation_correlation_id == second_delegation
    assert first.delegation_correlation_id == first_delegation


def test_window_expiry_verifies_again(clock: _Clock) -> None:
    _run(_command("OMN-17427"))
    clock.now += _WINDOW_S + 1

    _run(_command("OMN-17427"))

    assert _Collector.collected == ["OMN-17427", "OMN-17427"]


def test_a_verdict_that_only_ran_out_of_budget_covers_its_repeats() -> None:
    """OMN-27905: a rerun inside the window spends the same budget on the same checks.

    The pod's measured cost of one record of a ticket whose checks do not fit the budget is the
    whole budget (536 s of the 540 s start budget for OMN-17427), and the topic holds 151 such
    records of it. Its checks run in a fixed order, so the repeat reaches the same unverifiable
    checks and answers the same verdict after the same wait.
    """
    _Collector.result = _unverifiable()
    first_delegation, second_delegation = uuid4(), uuid4()

    first = _run(_command("OMN-17427", delegation=first_delegation))
    second_command = _command("OMN-17427", delegation=second_delegation)
    second = _run(second_command)

    assert first.status is not EnumDodVerifyStatus.VERIFIED
    assert _Collector.collected == ["OMN-17427"]
    assert second.status is first.status
    assert second.checks == first.checks
    assert second.correlation_id == second_command.correlation_id
    assert second.delegation_correlation_id == second_delegation


@pytest.mark.parametrize(
    "cause",
    [
        cause
        for cause in EnumEvidenceUnverifiableCause
        if cause is not EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED
    ],
)
def test_a_verdict_unverifiable_for_any_other_cause_is_never_reused(
    cause: EnumEvidenceUnverifiableCause,
) -> None:
    """Every other cause says something about the host or its inputs, which can change."""
    _Collector.result = ModelEvidenceCheckResult(
        evidence_id="dod-1",
        description="a check that could not be evaluated",
        status=EnumEvidenceCheckStatus.SKIPPED,
        message="not evaluated",
        unverifiable_cause=cause,
    )

    _run(_command("OMN-17427"))
    _run(_command("OMN-17427"))

    assert _Collector.collected == ["OMN-17427", "OMN-17427"]


def test_a_budget_unverifiable_check_beside_another_cause_is_never_reused() -> None:
    _Collector.result = _unverifiable()
    other = ModelEvidenceCheckResult(
        evidence_id="dod-2",
        description="a check that could not be evaluated",
        status=EnumEvidenceCheckStatus.SKIPPED,
        message="not evaluated",
        unverifiable_cause=EnumEvidenceUnverifiableCause.HERMETIC_ENV_UNAVAILABLE,
    )

    class _Both(_Collector):
        def collect(
            self,
            ticket_id: str,
            contract_path: str | None = None,
            execution_audience: EnumDodVerifyExecutionAudience = (
                EnumDodVerifyExecutionAudience.HOSTED
            ),
        ) -> list[ModelEvidenceCheckResult]:
            type(self).collected.append(ticket_id)
            return [_unverifiable(), other]

    class _BothHandler(HandlerDodVerify):
        def _make_collector(self) -> EvidenceCollector:
            return _Both()

    _BothHandler()._handle_typed(_command("OMN-17427"))
    _BothHandler()._handle_typed(_command("OMN-17427"))

    assert _Collector.collected == ["OMN-17427", "OMN-17427"]


def test_no_window_declared_verifies_every_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(COVERED_WINDOW_ENV, raising=False)

    _run(_command("OMN-17427"))
    _run(_command("OMN-17427"))

    assert _Collector.collected == ["OMN-17427", "OMN-17427"]


@pytest.mark.parametrize("raw", ["", "abc", "0", "-5"])
def test_unusable_window_is_no_window(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv(COVERED_WINDOW_ENV, raw)

    _run(_command("OMN-17427"))
    _run(_command("OMN-17427"))

    assert len(_Collector.collected) == 2


def test_other_ticket_and_dry_run_and_other_audience_are_not_covered() -> None:
    _run(_command("OMN-17427"))
    _run(_command("OMN-24239"))
    _run(_command("OMN-17427", dry_run=True))
    _run(_command("OMN-17427", audience=EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE))

    assert _Collector.collected == [
        "OMN-17427",
        "OMN-24239",
        "OMN-17427",
        "OMN-17427",
    ]


def test_a_dispatch_budget_deferral_is_kept_beside_any_other_cause() -> None:
    """OMN-27905: the production deferral carries the dispatch-budget marker.

    It makes the verdict UNRESOLVED, and on the recorded ticket a dirty product clone refuses four
    more checks. The repeat would still spend the same budget, so it is answered from the verdict.
    """
    deferred = ModelEvidenceCheckResult(
        evidence_id="dod-1",
        description="a check the dispatch budget did not start",
        status=EnumEvidenceCheckStatus.SKIPPED,
        message=f"{DISPATCH_BUDGET_MARKER} the budget was spent",
        unverifiable_cause=EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED,
    )
    dirty = ModelEvidenceCheckResult(
        evidence_id="dod-2",
        description="a check whose product clone reads dirty",
        status=EnumEvidenceCheckStatus.SKIPPED,
        message="product clone is dirty",
        unverifiable_cause=EnumEvidenceUnverifiableCause.PRODUCT_CLONE_FRESHNESS_UNKNOWN,
    )

    class _Deferred(_Collector):
        def collect(
            self,
            ticket_id: str,
            contract_path: str | None = None,
            execution_audience: EnumDodVerifyExecutionAudience = (
                EnumDodVerifyExecutionAudience.HOSTED
            ),
        ) -> list[ModelEvidenceCheckResult]:
            type(self).collected.append(ticket_id)
            return [deferred, dirty]

    class _DeferredHandler(HandlerDodVerify):
        def _make_collector(self) -> EvidenceCollector:
            return _Deferred()

    first = _DeferredHandler()._handle_typed(_command("OMN-17427"))
    second = _DeferredHandler()._handle_typed(_command("OMN-17427"))

    assert first.status is EnumDodVerifyStatus.UNRESOLVED
    assert _Collector.collected == ["OMN-17427"]
    assert second.status is first.status
    assert second.checks == first.checks


def test_node_contract_declares_the_window_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The contract declares the covered-window setting the settings model reads."""
    env_prefix = ModelDodVerifyCoveredSettings.model_config["env_prefix"]
    declared_envs = [
        (env_prefix + field_name).upper()
        for field_name in ModelDodVerifyCoveredSettings.model_fields
    ]
    assert declared_envs == [COVERED_WINDOW_ENV]
    contract_path = Path(covered_verdicts.__file__).parents[1] / "contract.yaml"
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    assert contract_declares(contract, COVERED_WINDOW_ENV)
    entry = contract["env_dependencies"][COVERED_WINDOW_ENV]
    assert entry["required"] is False
    assert (
        entry["default"]
        == ModelDodVerifyCoveredSettings.model_fields["covered_window_s"].default
    )
    monkeypatch.setenv(COVERED_WINDOW_ENV, entry["default"])
    assert covered_verdicts.covered_window_s() is None


@pytest.mark.parametrize(
    "update",
    [
        {"status": EnumDodVerifyStatus.UNRESOLVED},
        {"unresolved_cause": next(iter(EnumDodVerifyUnresolvedCause))},
    ],
)
def test_an_undecided_verdict_is_not_kept(update: dict[str, object]) -> None:
    """An undecided verdict is not kept for covering repeats."""
    command = _command("OMN-17427")
    _Collector.result = _decided()
    decided = _Handler()._handle_typed(command)
    covered_verdicts.clear()
    covered_verdicts.keep(command, decided)
    assert covered_verdicts.covering_verdict(command) is not None
    covered_verdicts.clear()
    covered_verdicts.keep(command, decided.model_copy(update=update))
    assert covered_verdicts.covering_verdict(command) is None
