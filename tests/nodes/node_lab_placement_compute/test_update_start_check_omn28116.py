# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab dev update starts by the shared admission limits, not by load per processor alone (OMN-28116)."""

from __future__ import annotations

import functools
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.handlers.admit_bars_overlay import load_admit_bars
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.nodes.node_lab_placement_compute.handlers import (
    handler_lab_pool_place as start_check,
)
from omnimarket.nodes.node_lab_placement_compute.models.model_lab_update_start_check import (
    ModelLabUpdateStartCheckRequest,
)
from tests.helpers.admit_limits import ADMIT_DOCUMENT, ADMIT_LIMITS, AdmitStore

NOW = datetime(2026, 12, 29, 13, 0, tzinfo=UTC)
HOST = "lab-a"


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> AdmitStore:
    store = AdmitStore(ADMIT_DOCUMENT)
    monkeypatch.setattr(
        start_check,
        "load_admit_bars",
        functools.partial(load_admit_bars, environ={}, store=store),
    )
    return store


def reading(host: str = HOST, **fields: Any) -> ModelHostCapacityAdvertisement:
    values: dict[str, Any] = {
        "host_name": host,
        "cores": 10,
        "load1": 25.0,
        "mem_available_bytes": 64 * 1024**3,
        "advertised_at": NOW,
        "cadence_seconds": 15,
        "cpu_psi_avg60": 12.0,
        "io_psi_avg60": 8.0,
    }
    values.update(fields)
    return ModelHostCapacityAdvertisement(**values)


def judge(
    *ads: ModelHostCapacityAdvertisement, hosts: tuple[str, ...] = (HOST,)
) -> Any:
    return start_check.HandlerLabUpdateStartCheck().handle(
        ModelLabUpdateStartCheckRequest(
            advertisements=ads, hosts=hosts, evaluated_at=NOW
        )
    )


def test_high_load_with_pressure_under_the_limits_starts(stored: AdmitStore) -> None:
    result = judge(reading())
    assert result.start is True
    assert result.verdicts[0].load_per_core == 2.5


@pytest.mark.parametrize(
    ("field", "name"), [("cpu_psi_avg60", "CPU"), ("io_psi_avg60", "IO")]
)
def test_a_pressure_over_its_limit_refuses_and_names_it(
    stored: AdmitStore, field: str, name: str
) -> None:
    result = judge(reading(load1=1.0, **{field: 75.0}))
    assert result.start is False
    assert f"{name} pressure 75.0%" in result.verdicts[0].reason


def test_an_unread_pressure_leaves_load_deciding(stored: AdmitStore) -> None:
    assert judge(reading(io_psi_avg60=None)).start is False
    assert judge(reading(io_psi_avg60=None, load1=5.0)).start is True


def test_the_stored_value_is_the_limit_in_force(stored: AdmitStore) -> None:
    assert judge(reading()).start is True
    stored.document = {"admit": {**ADMIT_LIMITS, "max_cpu_psi": 10.0}}
    assert judge(reading()).start is False


def test_unread_limits_refuse_and_name_the_keys(stored: AdmitStore) -> None:
    stored.document = None
    result = judge(reading(load1=1.0))
    assert result.start is False
    assert "admit.max_cpu_psi" in result.detail


@pytest.mark.parametrize(
    "ads",
    [
        (),
        (reading(advertised_at=NOW - timedelta(seconds=31)),),
    ],
)
def test_a_named_host_without_a_fresh_reading_refuses(
    stored: AdmitStore, ads: tuple[ModelHostCapacityAdvertisement, ...]
) -> None:
    result = judge(*ads)
    assert result.start is False
    assert "no fresh reading" in result.verdicts[0].reason


def test_only_the_named_hosts_are_judged(stored: AdmitStore) -> None:
    result = judge(reading(), reading("lab-b", cpu_psi_avg60=99.0))
    assert result.start is True
    assert [v.host_name for v in result.verdicts] == [HOST]
