# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The soak reader counts continuous healthy hours of a release's digests (OMN-27237, plan T3 AC2).

Each fixture breaks the soak one way and asserts the reported hours count only the time after
the break; the control run proves an unbroken soak reports its full span.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_lab_soak_reader_compute.handlers.handler_lab_soak_reader import (
    HandlerLabSoakReader,
)
from omnimarket.nodes.node_lab_soak_reader_compute.models.model_lab_soak_reader import (
    ModelLabSoakObservation,
    ModelLabSoakReaderRequest,
)

pytestmark = pytest.mark.unit

DIGESTS = ("sha256:" + "a" * 64,)
OTHER = ("sha256:" + "b" * 64,)
MINUTE = 60
HOUR = 3600


def _obs(
    at: int,
    *,
    healthy: bool = True,
    green: bool = True,
    digests: tuple[str, ...] = DIGESTS,
) -> ModelLabSoakObservation:
    return ModelLabSoakObservation(
        observed_at=at, containers_healthy=healthy, checks_green=green, digests=digests
    )


def _read(observations: list[ModelLabSoakObservation], now: int):
    return HandlerLabSoakReader().handle(
        ModelLabSoakReaderRequest(
            digests=DIGESTS,
            started_at=0,
            now=now,
            telemetry_gap_seconds=300,
            observation_max_age_seconds=600,
            observations=tuple(observations),
        )
    )


def _every_minute(start: int, end: int, **kw) -> list[ModelLabSoakObservation]:
    return [_obs(t, **kw) for t in range(start, end + 1, MINUTE)]


def test_an_unbroken_soak_reports_its_full_span() -> None:
    result = _read(_every_minute(0, 5 * HOUR), now=5 * HOUR)
    assert result.hours == pytest.approx(5.0)
    assert result.reset_reason == ""


def test_one_unhealthy_minute_resets_the_clock() -> None:
    obs = _every_minute(0, 2 * HOUR) + [_obs(2 * HOUR + MINUTE, healthy=False)]
    obs += _every_minute(2 * HOUR + 2 * MINUTE, 5 * HOUR)
    result = _read(obs, now=5 * HOUR)
    assert result.hours == pytest.approx((3 * HOUR - MINUTE) / HOUR, abs=0.01)
    assert result.reset_reason == "unhealthy"
    assert result.reset_at == 2 * HOUR + MINUTE


def test_a_red_check_resets_the_clock() -> None:
    obs = _every_minute(0, HOUR) + [_obs(HOUR + MINUTE, green=False)]
    obs += _every_minute(HOUR + 2 * MINUTE, 3 * HOUR)
    result = _read(obs, now=3 * HOUR)
    assert result.reset_reason == "red_check"
    assert result.hours < 2.0


def test_a_six_minute_telemetry_gap_resets_the_clock() -> None:
    obs = _every_minute(0, HOUR) + _every_minute(HOUR + 6 * MINUTE, 3 * HOUR)
    result = _read(obs, now=3 * HOUR)
    assert result.reset_reason == "telemetry_gap"
    assert result.reset_at == HOUR + 6 * MINUTE
    assert result.hours == pytest.approx((2 * HOUR - 6 * MINUTE) / HOUR, abs=0.01)


def test_a_five_minute_gap_does_not_reset() -> None:
    obs = _every_minute(0, HOUR) + _every_minute(HOUR + 5 * MINUTE, 3 * HOUR)
    result = _read(obs, now=3 * HOUR)
    assert result.reset_reason == ""
    assert result.hours == pytest.approx(3.0)


def test_a_stale_green_observation_counts_no_hours() -> None:
    result = _read(_every_minute(0, 2 * HOUR), now=2 * HOUR + 11 * MINUTE)
    assert result.hours == 0.0
    assert result.reset_reason == "stale_observation"


def test_a_change_of_the_slot_digests_resets_the_clock() -> None:
    obs = _every_minute(0, HOUR) + _every_minute(HOUR + MINUTE, 3 * HOUR, digests=OTHER)
    result = _read(obs, now=3 * HOUR)
    assert result.hours == 0.0
    assert result.reset_reason == "digests_changed"


def test_no_observation_inside_the_first_gap_resets_from_the_start() -> None:
    result = _read(_every_minute(10 * MINUTE, 2 * HOUR), now=2 * HOUR)
    assert result.reset_reason == "telemetry_gap"
    assert result.hours == pytest.approx((2 * HOUR - 10 * MINUTE) / HOUR, abs=0.01)


def test_no_observations_report_zero() -> None:
    result = _read([], now=HOUR)
    assert result.hours == 0.0
    assert result.reset_reason == "no_observation"
