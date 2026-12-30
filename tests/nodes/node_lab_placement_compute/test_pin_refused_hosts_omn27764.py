# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Placement pins the next admitted host and names the cause when every host is refused (OMN-27764).

Exemplar: tests/nodes/node_lab_placement_compute/test_readonly_pinned_paged_host_omn27399.py.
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

NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
GIB = 1024**3
REPO = "OmniNode-ai/omnimarket"


def _ad(host: str, tools: list[str], max_units: int = 2, running: int = 0):
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=8,
        load1=0.5,
        mem_available_bytes=40 * GIB,
        tools=["git", *tools],
        running_units=running,
        max_units=max_units,
        cadence_seconds=10,
        advertised_at=NOW - timedelta(seconds=1),
    )


def _place(*ads: ModelHostCapacityAdvertisement, repo: str = "") -> ModelPlacement:
    table = ModelLabHostsTable(
        hosts=tuple(ModelLabHostRow(name=a.host_name, target=a.host_name) for a in ads)
    )
    return HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            advertisements=ads, evaluated_at=NOW, table=table, repo=repo
        )
    )


@pytest.mark.parametrize(
    ("marker", "word"),
    [
        ("disk-watermark:page", "disk watermark"),
        ("run-root-writable:false", "run root"),
    ],
)
def test_watermark_pin_places_the_other_host(marker: str, word: str) -> None:
    roomy = _ad("pool-a", [marker], max_units=8)
    other = _ad("pool-b", [], max_units=1)
    placement = _place(roomy, other)
    assert placement.decision is EnumPlacementDecision.PLACED
    assert placement.host_name == "pool-b"
    refused = next(v for v in placement.verdicts if v.host_name == "pool-a")
    assert not refused.eligible
    assert word in refused.reason


def test_clone_marker_pin_places_the_next_admitted_host() -> None:
    no_clone = _ad("pool-a", ["clone-root:read"], max_units=8)
    has_clone = _ad(
        "pool-b", ["clone-root:read", "clone-writable:omnimarket:true"], max_units=1
    )
    placement = _place(no_clone, has_clone, repo=REPO)
    assert placement.decision is EnumPlacementDecision.PLACED
    assert placement.host_name == "pool-b"
    refused = next(v for v in placement.verdicts if v.host_name == "pool-a")
    assert "clone" in refused.reason


@pytest.mark.parametrize(
    ("tools_a", "tools_b", "cause", "repo"),
    [
        (
            ["disk-watermark:page"],
            ["disk-watermark:page"],
            EnumRefusalReason.DISK_WATERMARK,
            "",
        ),
        (
            ["run-root-writable:false"],
            ["run-root-writable:false"],
            EnumRefusalReason.RUN_ROOT,
            "",
        ),
        (["clone-root:read"], ["clone-root:read"], EnumRefusalReason.CLONE, REPO),
    ],
)
def test_all_paged_reason_names_the_cause(
    tools_a: list[str], tools_b: list[str], cause: EnumRefusalReason, repo: str
) -> None:
    placement = _place(_ad("pool-a", tools_a), _ad("pool-b", tools_b), repo=repo)
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert placement.refusal is cause
    assert placement.refusal is not EnumRefusalReason.HOST_TABLE
    assert "pool-a: " in placement.detail
    assert "pool-b: " in placement.detail


def test_all_paged_reason_mixed_causes_still_names_a_gate_cause() -> None:
    placement = _place(
        _ad("pool-a", ["disk-watermark:page"]),
        _ad("pool-b", ["run-root-writable:false"]),
    )
    assert placement.refusal is EnumRefusalReason.DISK_WATERMARK
    assert "run root" in placement.detail


def test_all_paged_reason_not_used_when_a_host_is_merely_busy() -> None:
    placement = _place(
        _ad("pool-a", ["disk-watermark:page"]),
        _ad("pool-b", [], max_units=1, running=1),
    )
    assert placement.refusal is EnumRefusalReason.OVER_CAPACITY
