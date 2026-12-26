# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC8: the delegation check scan alarms a model's failure share through the lab alarm delivery command."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.models.model_delegation_model_failure_share import (
    ModelModelAttemptCount,
    ModelModelFailureBound,
)
from omnimarket.models.overlay_documents.model_delegation_health_overlay import (
    ModelDelegationHealthOverlay,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.inmemory_adapters import (
    InMemoryChangeSource,
    InMemoryClaims,
    InMemoryRunSource,
    InMemorySeenStore,
    RecordingPublisher,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.model_failure_source import (
    StoreModelFailureSource,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers.handler_delegation_check_regression import (
    RegressionScan,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRegressionScanRequest,
    ModelRegressionScanResult,
)
from omnimarket.nodes.node_delegation_check_transition_effect.protocols import (
    ModelModelFailureReading,
)
from tests.unit.regression_support import settings

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)
CONDITION = "delegation_model_failure_share"


class _Reading:
    def __init__(self, reading: ModelModelFailureReading) -> None:
        self._reading = reading

    def read(self, now: datetime) -> ModelModelFailureReading:
        return self._reading


def _scan(source: Any) -> ModelRegressionScanResult:
    return RegressionScan(
        settings=settings(),
        runs=InMemoryRunSource({}),
        changes=InMemoryChangeSource(()),
        claims=InMemoryClaims({}),
        seen=InMemorySeenStore(),
        publisher=RecordingPublisher(),
        model_failures=source,
    ).handle(ModelRegressionScanRequest(now=NOW))


def _share_requests(
    result: ModelRegressionScanResult,
) -> list[ModelLabAlarmDeliveryRequest]:
    return [a for a in result.alarms if a.condition == CONDITION]


def _reading(*counts: ModelModelAttemptCount) -> _Reading:
    return _Reading(
        ModelModelFailureReading(
            bound=ModelModelFailureBound(share_percent=50, min_attempts=10),
            counts=counts,
            window_minutes=60,
        )
    )


def _count(model: str, cut: int) -> ModelModelAttemptCount:
    return ModelModelAttemptCount(
        model=model, backend_id="local-coder", attempts=20, length_cut=cut
    )


def test_model_failure_share_scan_alarms_only_the_model_over_the_bound() -> None:
    (request,) = _share_requests(
        _scan(_reading(_count("model-a", 14), _count("model-b", 1)))
    )

    assert request.outcome is EnumDeliveryCondition.ALARM
    assert [a.subject for a in request.alarms] == ["model-a@local-coder"]
    assert "14 of 20" in request.alarms[0].detail
    assert "length_cut=14" in request.alarms[0].detail
    assert request.cleared_subjects == ("model-b@local-coder",)


def test_model_failure_share_scan_clears_when_every_model_is_under() -> None:
    (request,) = _share_requests(_scan(_reading(_count("model-a", 1))))

    assert request.outcome is EnumDeliveryCondition.OK


def test_model_failure_share_scan_without_stored_numbers_reads_unreadable() -> None:
    source = StoreModelFailureSource(
        {},
        settings=lambda: ModelDelegationHealthOverlay(required_local_model="model-a"),
    )

    result = _scan(source)

    (request,) = _share_requests(result)
    assert request.outcome is EnumDeliveryCondition.INDETERMINATE
    assert request.evidence.startswith("UNREADABLE")
    assert "model failure share" in result.model_failures_unread


class _Reader:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def query(self, table: str, **_: object) -> list[dict[str, object]]:
        return self._rows

    def close(self) -> None:
        return None


def _stored(row_limit: int) -> ModelDelegationHealthOverlay:
    return ModelDelegationHealthOverlay(
        required_local_model="model-a",
        model_failure_share_percent=50,
        model_failure_min_attempts=2,
        model_failure_window_minutes=60,
        model_failure_row_limit=row_limit,
    )


def _row(age_minutes: int, *, shadow: bool = False) -> dict[str, object]:
    attempt = {"model_id": "model-a", "backend_id": "local-coder"}
    return {
        "timestamp": NOW - timedelta(minutes=age_minutes),
        "is_shadow": shadow,
        "attempt_history": [
            {**attempt, "finish_reason": "length", "truncated": True},
            {**attempt, "failure_class": "timeout"},
            {**attempt, "http_status": 500},
            {**attempt, "finish_reason": "stop", "http_status": 200},
        ],
    }


def test_model_failure_share_source_tallies_the_real_runs_in_the_window() -> None:
    rows = [_row(1), _row(2, shadow=True), _row(90)]
    source = StoreModelFailureSource(
        {}, settings=lambda: _stored(50), open_reader=lambda: _Reader(rows)
    )

    (count,) = source.read(NOW).counts

    assert (count.attempts, count.length_cut, count.time_limit, count.http_error) == (
        4,
        1,
        1,
        1,
    )


def test_model_failure_share_source_refuses_a_cut_off_window() -> None:
    source = StoreModelFailureSource(
        {}, settings=lambda: _stored(1), open_reader=lambda: _Reader([_row(1)])
    )

    assert "row limit" in source.read(NOW).unreadable
