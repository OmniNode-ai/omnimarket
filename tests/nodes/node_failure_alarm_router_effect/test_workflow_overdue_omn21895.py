# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A workflow whose newest run is older than the declared age raises one alarm (OMN-21895).

The sibling pin train's last run was 2026-11-10 and nothing said so.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from omnimarket.nodes.node_failure_alarm_router_effect.handler import (
    HandlerFailureAlarmRouter,
)
from omnimarket.nodes.node_failure_alarm_router_effect.models import (
    ModelFailureAlarmRequest,
)
from tests.nodes.node_failure_alarm_router_effect.helpers import (
    NOW,
    ORCHESTRATOR,
    FakePorts,
    base_rows,
)

pytestmark = pytest.mark.unit

TRAIN = "Sibling pin train"
MAX_AGE_HOURS = 24.0


def _stamp(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _listing(*hours_ago: float) -> list[str]:
    """The one-line envelope ``onex scm run-list`` prints."""
    runs = [{"name": TRAIN, "created_at": _stamp(h)} for h in hours_ago]
    return ["bus-binding lane=dev", json.dumps({"result": {"runs": runs}})]


def _fire(ports: FakePorts, *, max_age: float | None = MAX_AGE_HOURS):
    return HandlerFailureAlarmRouter(ports=ports).handle(
        ModelFailureAlarmRequest(now=NOW, workflow_max_age_hours=max_age)
    )


def _overdue_alarms(result) -> list[str]:
    return [a.subject for a in result.alarms if a.failure_class == "workflow-overdue"]


def test_a_run_older_than_two_days_raises_one_alarm_and_no_second() -> None:
    ports = FakePorts(base_rows(), workflow_runs=_listing(49, 73))
    first = _fire(ports)
    assert _overdue_alarms(first) == [TRAIN]
    assert first.alarms[0].delivered_to == ("orchestrator-inbox", "operator-push")
    assert len(ports.pushed) == 1
    assert ORCHESTRATOR in ports.pushed[0] or TRAIN in ports.pushed[0]
    assert _overdue_alarms(_fire(ports)) == []
    assert len(ports.pushed) == 1


def test_a_fresh_run_raises_nothing() -> None:
    ports = FakePorts(base_rows(), workflow_runs=_listing(3, 73))
    assert _overdue_alarms(_fire(ports)) == []
    assert ports.pushed == []


def test_a_new_run_resolves_the_alarm_and_a_later_silence_alarms_again() -> None:
    ports = FakePorts(base_rows(), workflow_runs=_listing(49))
    _fire(ports)
    ports.workflow_runs = _listing(0, 49)
    recovered = _fire(ports)
    assert [r.cause for r in recovered.resolved] == [f"workflow-overdue:{TRAIN}"]
    later = HandlerFailureAlarmRouter(ports=ports).handle(
        ModelFailureAlarmRequest(
            now=NOW + timedelta(hours=30), workflow_max_age_hours=MAX_AGE_HOURS
        )
    )
    assert _overdue_alarms(later) == [TRAIN]


@pytest.mark.parametrize(
    ("runs", "max_age", "reason"),
    [
        (_listing(), MAX_AGE_HOURS, "zero runs"),
        (_listing(49), None, "workflow_max_age_hours"),
        (None, MAX_AGE_HOURS, "workflow_runs_command"),
    ],
)
def test_a_source_that_cannot_be_judged_is_a_named_gap(
    runs: list[str] | None, max_age: float | None, reason: str
) -> None:
    ports = FakePorts(base_rows(), workflow_runs=runs)
    result = _fire(ports, max_age=max_age)
    assert _overdue_alarms(result) == []
    assert any(
        g.failure_class == "workflow-overdue" and reason in g.reason
        for g in result.gaps
    )
