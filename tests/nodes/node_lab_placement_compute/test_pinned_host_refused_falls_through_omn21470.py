# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A requested host refused for drain, capacity or full slots does not strand the unit (OMN-21470 AC9).

Exemplar: tests/nodes/node_lab_placement_compute/test_pin_refused_hosts_omn27764.py.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    EnumRefusalReason,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
GIB = 1024**3


def _ad(host: str, **changes: object) -> ModelHostCapacityAdvertisement:
    ad = ModelHostCapacityAdvertisement(
        host_name=host,
        cores=8,
        load1=0.5,
        mem_available_bytes=40 * GIB,
        tools=["git"],
        running_units=0,
        max_units=2,
        cadence_seconds=10,
        advertised_at=NOW - timedelta(seconds=1),
    )
    return ad.model_copy(update=changes)


def _place(*ads: ModelHostCapacityAdvertisement, **stated: object) -> ModelPlacement:
    table = ModelLabHostsTable(
        hosts=tuple(ModelLabHostRow(name=a.host_name, target=a.host_name) for a in ads)
    )
    return HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest.model_validate(
            {
                "advertisements": ads,
                "evaluated_at": NOW,
                "table": table,
                "only_host": "pool-a",
                **stated,
            }
        )
    )


DRAINING = {"tools": ["git", "draining-until:2026-12-28T14:00:00Z"]}
REFUSED_PINS = [
    pytest.param(DRAINING, "draining", id="drain"),
    pytest.param({"capacity_refusal": "swap-in"}, "capacity:", id="capacity"),
    pytest.param({"running_units": 2}, "unit slots busy", id="slots"),
    pytest.param({"mem_available_bytes": GIB}, "free memory", id="memory"),
]


@pytest.mark.parametrize(("changes", "word"), REFUSED_PINS)
def test_refused_requested_host_is_replaced(
    changes: dict[str, object], word: str
) -> None:
    placement = _place(_ad("pool-a", **changes), _ad("pool-b"))
    assert placement.decision is EnumPlacementDecision.PLACED
    assert placement.host_name == "pool-b"
    assert placement.replaced_from == "pool-a"
    requested = next(v for v in placement.verdicts if v.host_name == "pool-a")
    assert word in requested.reason
    assert "re-placed: pool-a did not take the unit" in placement.describe()


@pytest.mark.parametrize(("changes", "word"), REFUSED_PINS)
def test_read_only_request_stays_on_its_host(
    changes: dict[str, object], word: str
) -> None:
    placement = _place(_ad("pool-a", **changes), _ad("pool-b"), read_only=True)
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert placement.replaced_from == ""
    other = next(v for v in placement.verdicts if v.host_name == "pool-b")
    assert other.reason == "not the requested host"


def test_strict_request_stays_on_its_host() -> None:
    placement = _place(_ad("pool-a", **DRAINING), _ad("pool-b"), strict_host=True)
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert placement.replaced_from == ""


def test_replacement_meets_the_same_bars_and_slot_count() -> None:
    placement = _place(
        _ad("pool-a", **DRAINING),
        _ad("pool-b", running_units=2),
        _ad("pool-c", mem_available_bytes=GIB),
    )
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert placement.refusal is EnumRefusalReason.OVER_CAPACITY
    reasons = {v.host_name: v.reason for v in placement.verdicts}
    assert "unit slots busy" in reasons["pool-b"]
    assert "free memory" in reasons["pool-c"]


def test_requested_host_refused_for_another_cause_is_not_replaced() -> None:
    placement = _place(
        _ad("pool-a", tools=["git", "disk-watermark:page"]), _ad("pool-b")
    )
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert placement.replaced_from == ""


def test_admitted_requested_host_is_kept() -> None:
    placement = _place(_ad("pool-a", load1=4.0), _ad("pool-b"))
    assert placement.host_name == "pool-a"
    assert placement.replaced_from == ""
