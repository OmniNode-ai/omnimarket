# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host whose lab-run runs directory is read-only advertises it and pool placement skips it (OMN-23384).

A read-only runs directory made every lane's prepare step fail on the host (exit 70) while the host stayed the freest
one. The golden test places a host whose runs directory is writable; the error tests skip a host whose directory reads
read-only and keep one whose directory is absent (unread) placeable.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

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
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_host_capacity_advertise_effect import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    RUN_ROOT_WRITABLE_TOOL_PREFIX,
    HostReading,
    run_root_writable_from_tools,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 12, 5, 6, 0, 0, tzinfo=UTC)
GIB = 1024**3


class _Reader:
    def read(self, tools: list[str]) -> HostReading:
        return HostReading(
            cores=8, load1=0.5, mem_available_bytes=40 * GIB, tools=("git",)
        )


def _advertise(run_root: Path) -> ModelHostCapacityAdvertisement:
    handler = HandlerHostCapacityAdvertiseEffect(
        reader=_Reader(),
        now=lambda: NOW,
        watermark=lambda _host: (),
        run_root=lambda: run_root,
    )
    return handler.handle(
        ModelHostCapacityProbeRequest(
            host_name="pool-a",
            tools=[],
            running_units=0,
            max_units=2,
            cadence_seconds=10,
        )
    )


def _place(ad: ModelHostCapacityAdvertisement) -> ModelPlacement:
    table = ModelLabHostsTable(hosts=(ModelLabHostRow(name="pool-a", target="pool-a"),))
    return HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            advertisements=(
                ad.model_copy(update={"advertised_at": NOW - timedelta(seconds=1)}),
            ),
            evaluated_at=NOW,
            table=table,
        )
    )


def test_golden_chain_a_writable_runs_directory_advertises_no_token_and_is_placed(
    tmp_path: Path,
) -> None:
    ad = _advertise(tmp_path)
    assert run_root_writable_from_tools(ad.tools) is True
    assert _place(ad).decision is EnumPlacementDecision.PLACED


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes through mode 555")
def test_error_chain_a_read_only_runs_directory_advertises_false_and_takes_no_unit(
    tmp_path: Path,
) -> None:
    tmp_path.chmod(0o555)
    try:
        ad = _advertise(tmp_path)
    finally:
        tmp_path.chmod(0o755)
    assert run_root_writable_from_tools(ad.tools) is False
    placement = _place(ad)
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert "run root" in placement.verdicts[0].reason


def test_error_chain_an_unwritable_reading_refuses_placement_without_a_chmod(
    tmp_path: Path,
) -> None:
    ad = _advertise(tmp_path).model_copy(
        update={"tools": [RUN_ROOT_WRITABLE_TOOL_PREFIX + "false"]}
    )
    assert _place(ad).decision is EnumPlacementDecision.REFUSED


def test_a_host_with_no_runs_directory_yet_reads_unknown_and_stays_placeable(
    tmp_path: Path,
) -> None:
    ad = _advertise(tmp_path / "absent")
    assert run_root_writable_from_tools(ad.tools) is None
    assert _place(ad).decision is EnumPlacementDecision.PLACED
