# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection lag alarm fires when a group's lag stays above its declared bound for 30 minutes (OMN-27557).

Failing controls: a dip to the bound inside the window, readings that do not reach back 30 minutes and a stale
newest reading each answer no fire.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.projection_lag.model_projection_lag_alarm import (
    ModelProjectionLagAlarmRequest,
    ModelProjectionLagReading,
)
from omnimarket.nodes.node_projection_lag_alarm_compute.handlers.handler_projection_lag_alarm import (
    HandlerProjectionLagAlarm,
)

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).parents[1]
    / "src/omnimarket/nodes/node_projection_lag_alarm_compute/contract.yaml"
)
POLICY = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))["alarm_policy"]
WATCHED = POLICY["watched"][0]
BOUND = WATCHED["lag_bound_events"]
NOW = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)


def _request(lags_by_minutes_ago: dict[int, int]) -> ModelProjectionLagAlarmRequest:
    return ModelProjectionLagAlarmRequest(
        consumer_group=WATCHED["consumer_group"],
        topic=WATCHED["topic"],
        readings=tuple(
            ModelProjectionLagReading(
                observed_at=NOW - timedelta(minutes=m), lag_events=lag
            )
            for m, lag in lags_by_minutes_ago.items()
        ),
        checked_at=NOW,
        lag_bound_events=BOUND,
        sustained_minutes=POLICY["sustained_minutes"],
        max_reading_age_minutes=POLICY["max_reading_age_minutes"],
    )


def _handle(lags: dict[int, int]):
    return HandlerProjectionLagAlarm().handle(_request(lags))


def test_projection_lag_alarm_declared_policy_is_thirty_minutes() -> None:
    assert POLICY["sustained_minutes"] == 30
    assert BOUND > 0


def test_projection_lag_alarm_fires_when_lag_stays_above_the_bound_for_30_minutes() -> (
    None
):
    result = _handle({35: 71000, 20: 71500, 10: 71800, 1: 71896})
    assert result.fire is True
    assert result.latest_lag_events == 71896
    assert result.above_bound_since == NOW - timedelta(minutes=35)
    assert result.dedupe_key.startswith("projection-lag:")


def test_projection_lag_alarm_holds_while_the_window_is_shorter_than_30_minutes() -> (
    None
):
    result = _handle({25: 71000, 10: 71500, 1: 71896})
    assert result.fire is False
    assert "reach back" in result.cause


def test_projection_lag_alarm_clears_on_a_reading_at_the_bound_inside_the_window() -> (
    None
):
    result = _handle({35: 71000, 20: BOUND, 1: 71896})
    assert result.fire is False
    assert "at or below the bound" in result.cause


def test_projection_lag_alarm_does_not_fire_on_a_stale_newest_reading() -> None:
    result = _handle({60: 71000, 45: 71500, 40: 71896})
    assert result.fire is False
    assert "stale" in result.cause


def test_projection_lag_alarm_does_not_fire_with_no_reading() -> None:
    result = _handle({})
    assert result.fire is False
    assert result.latest_lag_events is None


def test_projection_lag_alarm_falling_lag_still_fires_while_above_the_bound() -> None:
    assert _handle({40: 71896, 20: 60000, 1: 50000}).fire is True


def test_projection_lag_alarm_refuses_a_naive_time() -> None:
    with pytest.raises(ValueError, match="naive"):
        ModelProjectionLagReading(
            observed_at=datetime(2026, 12, 14, 17, 0), lag_events=1
        )
