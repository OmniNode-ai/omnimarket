# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The workflow-silent condition of node_lab_alarm (OMN-21895 AC7).

The sibling pin train last ran and nothing said so. A watched workflow with no successful run
inside its overlay bound is one alarm subject; the delivery's episode rule posts it once. An
unreadable run list is INDETERMINATE, never ALARM and never OK.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.models.lab_alarm_delivery import ModelLabAlarm
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryCanaryRunSource,
    InMemoryGrowthStreaks,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_workflow_silent import (
    CONDITION,
    HandlerWorkflowSilent,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_chain_canary import (
    ModelCanaryRun,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_workflow_silent import (
    EnumWorkflowSilentOutcome,
    ModelWorkflowSilentCommand,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelConditionPersistence,
    ModelWatchedWorkflow,
    ModelWorkflowSilentSettings,
)

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 11, 13, 6, 0, tzinfo=UTC)
_DAY = 86400.0
_TRAIN = ModelWatchedWorkflow(
    repository="example-org/example-repo",
    workflow="example-train.yml",
    branch="main",
    events=("repository_dispatch", "workflow_dispatch"),
    max_age_seconds=_DAY,
    per_page=20,
    timeout_seconds=45,
)
_SUBJECT = "workflow:example-org/example-repo example-train.yml@main"


def _run(age: timedelta, conclusion: str = "success") -> ModelCanaryRun:
    return ModelCanaryRun(
        id=7,
        event="workflow_dispatch",
        status="completed",
        conclusion=conclusion,
        created_at=_NOW - age,
    )


def _handle(source: InMemoryCanaryRunSource):  # type: ignore[no-untyped-def]
    handler = HandlerWorkflowSilent(
        settings=ModelWorkflowSilentSettings(
            workflows=(_TRAIN,),
            persistence=ModelConditionPersistence(
                persist_runs=1, streak_path=".onex_state/lab-alarm/ws.json"
            ),
        ),
        sources=lambda _watched: source,
        streaks=InMemoryGrowthStreaks(),
        delivery=None,
        clock=lambda: _NOW,
    )
    return handler.handle(ModelWorkflowSilentCommand(correlation_id="ws-1"))


def test_run_older_than_two_days_raises_one_alarm() -> None:
    result = _handle(InMemoryCanaryRunSource(runs=(_run(timedelta(days=2, hours=1)),)))
    assert result.outcome is EnumWorkflowSilentOutcome.ALARM
    assert len(result.alarms) == 1
    subject, _, detail = result.alarms[0].partition(": ")
    assert subject == _SUBJECT
    ModelLabAlarm(condition=CONDITION, subject=subject, detail=detail)


def test_run_inside_the_bound_is_ok() -> None:
    result = _handle(InMemoryCanaryRunSource(runs=(_run(timedelta(hours=3)),)))
    assert result.outcome is EnumWorkflowSilentOutcome.OK
    assert result.alarms == ()


def test_no_run_at_all_alarms() -> None:
    result = _handle(InMemoryCanaryRunSource(runs=()))
    assert result.outcome is EnumWorkflowSilentOutcome.ALARM


def test_only_failed_runs_inside_the_bound_alarm() -> None:
    runs = (_run(timedelta(hours=1), conclusion="failure"),)
    result = _handle(InMemoryCanaryRunSource(runs=runs))
    assert result.outcome is EnumWorkflowSilentOutcome.ALARM


def test_unreadable_runs_are_indeterminate() -> None:
    result = _handle(InMemoryCanaryRunSource(error="gateway did not answer"))
    assert result.outcome is EnumWorkflowSilentOutcome.INDETERMINATE
    assert result.alarms == ()
