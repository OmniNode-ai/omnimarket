# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A unit declared read-only and pinned to a disk-paged host is placed; a writing unit is still refused (OMN-27399).

Exemplar: tests/nodes/node_lab_work_unit_effect/test_disk_watermark_placement_omn23390.py.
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
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    DISK_WATERMARK_PAGE_TOOL,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
GIB = 1024**3


def _paged_ad(host: str = "pool-a") -> ModelHostCapacityAdvertisement:
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=8,
        load1=0.5,
        mem_available_bytes=40 * GIB,
        tools=["git", DISK_WATERMARK_PAGE_TOOL],
        running_units=0,
        max_units=2,
        cadence_seconds=10,
        advertised_at=NOW - timedelta(seconds=1),
    )


def _place(only_host: str | None = None, read_only: bool = False) -> ModelPlacement:
    table = ModelLabHostsTable(hosts=(ModelLabHostRow(name="pool-a", target="pool-a"),))
    return HandlerLabPoolPlace(environ={}).handle(
        ModelLabPoolPlaceRequest(
            advertisements=(_paged_ad(),),
            evaluated_at=NOW,
            table=table,
            only_host=only_host,
            read_only=read_only,
        )
    )


def test_ac1_a_paged_host_places_a_read_only_unit_pinned_to_it() -> None:
    placement = _place(only_host="pool-a", read_only=True)
    assert placement.decision is EnumPlacementDecision.PLACED


def test_ac2_the_same_paged_host_still_refuses_a_writing_unit() -> None:
    placement = _place(only_host="pool-a")
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert "disk watermark" in placement.verdicts[0].reason


def test_ac2_a_pinned_writing_unit_is_refused_even_when_pinned() -> None:
    placement = _place(only_host="pool-a", read_only=False)
    assert placement.decision is EnumPlacementDecision.REFUSED


def test_a_read_only_unit_that_is_not_pinned_is_still_refused_on_a_paged_host() -> None:
    placement = _place(read_only=True)
    assert placement.decision is EnumPlacementDecision.REFUSED
