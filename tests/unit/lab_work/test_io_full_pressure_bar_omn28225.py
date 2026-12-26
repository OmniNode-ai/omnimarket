# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28225 -- a host whose disk stalls every task is refused over the bar the settings store declares.

The figure is the ``full`` avg60 of ``/proc/pressure/io``; the advertisement carries it as an ``io-full-psi:``
pseudo-tool, which a reader that does not know it ignores. The bar here is the test's own value.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.handlers.admit_bars_overlay import load_admit_bars
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_host_capacity_compute import HandlerHostCapacity
from omnimarket.nodes.node_host_capacity_compute.models import (
    ModelHostCapacityReading,
    ModelHostCapacityRequest,
)
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumRefusalReason,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    IO_FULL_PSI_TOOL_PREFIX,
    io_full_psi_from_tools,
    io_full_psi_tools,
    read_psi_avg60,
)
from tests.helpers.admit_limits import ADMIT_LIMITS, AdmitStore

pytestmark = [pytest.mark.unit]

NOW = datetime(2026, 12, 26, 7, 30, tzinfo=UTC)
BAR = 5.0


def _place(full: float | None, *, bar: float | None = BAR) -> ModelPlacement:
    limits = dict(ADMIT_LIMITS)
    if bar is not None:
        limits["max_io_full_psi"] = bar
    ad = ModelHostCapacityAdvertisement(
        host_name="worker-e",
        cores=32,
        load1=1.0,
        mem_available_bytes=64 * 1024**3,
        tools=[] if full is None else [f"{IO_FULL_PSI_TOOL_PREFIX}{full}"],
        advertised_at=NOW,
        cadence_seconds=10,
        cpu_psi_avg60=1.0,
        io_psi_avg60=10.0,
    )
    placer = HandlerLabPoolPlace(
        environ={},
        down_hosts=lambda: (),
        bars_source=lambda environ: load_admit_bars(
            environ, store=AdmitStore({"admit": limits})
        ),
    )
    table = ModelLabHostsTable(
        hosts=(ModelLabHostRow(name="worker-e", target="worker-e"),)
    )
    return placer.handle(
        ModelLabPoolPlaceRequest(advertisements=(ad,), evaluated_at=NOW, table=table)
    )


def test_io_full_pressure_over_the_bar_is_refused_by_name() -> None:
    result = _place(6.2)
    assert result.refusal is EnumRefusalReason.OVER_CAPACITY
    assert result.verdicts[0].reason == "PRESSURE-OVER-BAR: IO full pressure 6.2% > 5%"


def test_io_full_pressure_under_the_bar_places() -> None:
    assert _place(1.8).placed


def test_io_full_pressure_unread_is_judged_as_before() -> None:
    assert _place(None).placed


def test_io_full_pressure_with_no_declared_bar_is_judged_as_before() -> None:
    assert _place(90.0, bar=None).placed


def test_io_full_pressure_invalid_stored_bar_is_refused_by_name() -> None:
    result = _place(1.0, bar=-1.0)
    assert result.refusal is EnumRefusalReason.ADMISSION_LIMITS_UNREAD
    assert "unread setting(s): admit.max_io_full_psi" in result.detail


def test_io_full_pressure_is_read_from_the_full_line(tmp_path: Path) -> None:
    (tmp_path / "io").write_text(
        "some avg10=0.00 avg60=9.36 avg300=1.00 total=1\n"
        "full avg10=0.00 avg60=6.41 avg300=0.00 total=0\n"
    )
    assert read_psi_avg60("io", tmp_path, line="full") == 6.41
    assert read_psi_avg60("io", tmp_path) == 9.36
    assert io_full_psi_from_tools(io_full_psi_tools(tmp_path)) == 6.41
    assert io_full_psi_tools(tmp_path / "absent") == ()


@pytest.mark.parametrize(("full", "admitted"), [(6.2, False), (1.8, True)])
@pytest.mark.usefixtures("host_capacity_overlay")
def test_io_full_pressure_refuses_in_the_capacity_node(
    full: float, admitted: bool
) -> None:
    from omnimarket.handlers.host_capacity_overlay import load_host_capacity_limits

    limits = load_host_capacity_limits().model_copy(update={"max_io_full_psi": BAR})
    verdict = HandlerHostCapacity().handle(
        ModelHostCapacityRequest(
            reading=ModelHostCapacityReading(
                host="pool-host",
                logical_cores=32,
                mem_total_gb=64.0,
                mem_avail_gb=48.0,
                load_one_minute=2.0,
                running_lanes=0,
                cpu_psi_avg60=1.0,
                io_psi_avg60=10.0,
                io_full_psi_avg60=full,
            ),
            limits=limits,
        )
    )
    assert verdict.admitted is admitted
    assert any("IO full pressure" in r for r in verdict.refusals) is not admitted
