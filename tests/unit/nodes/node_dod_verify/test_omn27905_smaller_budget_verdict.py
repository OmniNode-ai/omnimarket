# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A verdict a smaller dispatch budget cut short is not the answer for a larger one (OMN-27905).

The on-merge verification runs under its own budget and keeps its verdict for the covered window.
A start record of the same ticket has a larger budget, so the checks that ran out of time under the
smaller one get to run again.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.events.github import ModelPrMergedEvent
from omnimarket.models.model_dod_verify_completed_event import (
    ModelDodVerifyCompletedEvent,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify_on_merge import (
    HandlerDodVerifyOnMerge,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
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
    ON_MERGE_BUDGET_ENV,
    START_BUDGET_ENV,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

_TICKET = "OMN-17427"

_DECIDED = ModelEvidenceCheckResult(
    evidence_id="dod-1",
    description="a decided check",
    status=EnumEvidenceCheckStatus.FAILED,
    message="exit 1",
)
_DEFERRED = ModelEvidenceCheckResult(
    evidence_id="dod-2",
    description="a check the dispatch budget did not start",
    status=EnumEvidenceCheckStatus.SKIPPED,
    message=f"{DISPATCH_BUDGET_MARKER} the budget was spent",
    unverifiable_cause=EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED,
)
_TIMED_OUT = ModelEvidenceCheckResult(
    evidence_id="dod-2",
    description="a check whose ceiling ran out",
    status=EnumEvidenceCheckStatus.SKIPPED,
    message="command timed out",
    unverifiable_cause=EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED,
)


class _Collector(EvidenceCollector):
    results: list[ModelEvidenceCheckResult] = []
    collected: int = 0

    def collect(
        self,
        ticket_id: str,
        contract_path: str | None = None,
        execution_audience: EnumDodVerifyExecutionAudience = (
            EnumDodVerifyExecutionAudience.HOSTED
        ),
    ) -> list[ModelEvidenceCheckResult]:
        type(self).collected += 1
        return list(type(self).results)


class _Handler(HandlerDodVerify):
    def _make_collector(self) -> EvidenceCollector:
        return _Collector()


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    monkeypatch.setenv(COVERED_WINDOW_ENV, "900")
    monkeypatch.setenv(ON_MERGE_BUDGET_ENV, "300")
    monkeypatch.setenv(START_BUDGET_ENV, "540")
    covered_verdicts.clear()
    _Collector.collected = 0
    _Collector.results = [_DECIDED, _DEFERRED]


def _on_merge() -> ModelDodVerifyState | None:
    merged = ModelPrMergedEvent(
        event_id=str(uuid4()),
        repo="OmniNode-ai/omnimarket",
        branch="a-branch",
        pr_number=1,
        ticket=_TICKET,
        merged_at=datetime.now(tz=UTC).isoformat(),
        published_at=datetime.now(tz=UTC).isoformat(),
    )
    return HandlerDodVerifyOnMerge(verifier=_Handler()).handle(merged)


def _start_record() -> ModelDodVerifyState:
    command = ModelDodVerifyStartCommand(
        ticket_id=_TICKET,
        execution_audience=EnumDodVerifyExecutionAudience.HOSTED,
        correlation_id=uuid4(),
    )
    state = _Handler().handle(command)
    assert isinstance(state, ModelDodVerifyState)
    return state


@pytest.mark.parametrize("cut", [_DEFERRED, _TIMED_OUT], ids=["deferred", "timed-out"])
def test_a_start_record_runs_its_checks_after_a_cut_on_merge_verdict(
    cut: ModelEvidenceCheckResult,
) -> None:
    _Collector.results = [_DECIDED, cut]
    _on_merge()

    _start_record()

    assert _Collector.collected == 2


def test_an_equal_budget_is_still_answered_from_the_kept_verdict() -> None:
    first = _start_record()

    second = _start_record()

    assert _Collector.collected == 1
    assert second.checks == first.checks


def test_a_smaller_budget_is_answered_from_the_larger_one() -> None:
    _start_record()

    _on_merge()

    assert _Collector.collected == 1


def test_a_larger_budget_is_answered_from_a_verdict_nothing_cut() -> None:
    _Collector.results = [_DECIDED]
    _on_merge()

    _start_record()

    assert _Collector.collected == 1


def test_the_budget_is_not_part_of_the_published_verdict() -> None:
    published = _start_record().model_dump(mode="json")
    event = ModelDodVerifyCompletedEvent.model_validate(published)

    assert "dispatch_budget_s" not in published
    assert "dispatch_budget_s" not in event.model_dump(mode="json")


def test_a_record_with_no_declared_budget_is_still_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no start budget the record would run no check, so there is nothing to gain."""
    first = _on_merge()
    assert first is not None
    monkeypatch.delenv(START_BUDGET_ENV)

    second = _start_record()

    assert second.checks == first.checks
