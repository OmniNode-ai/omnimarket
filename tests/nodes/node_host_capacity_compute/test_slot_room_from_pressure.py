# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The slot cap counts CPU room from pressure when the reading carries it (OMN-27592).

Admission already judged a host by CPU and IO pressure while the cap still counted room from load
average, so a host whose load was high with low CPU pressure was admitted with no room beyond one unit.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.host_capacity_overlay import load_host_capacity_limits
from omnimarket.nodes.node_host_capacity_compute import HandlerHostCapacity
from omnimarket.nodes.node_host_capacity_compute.models import (
    ModelHostCapacityReading,
    ModelHostCapacityRequest,
    ModelHostCapacityVerdict,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_host_capacity_advertise_effect import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    HostReading,
)


class _Reader:
    def read(self, _tools: list[str]) -> HostReading:
        return HostReading(
            cores=32,
            load1=2.0,
            mem_available_bytes=48 * 1024**3,
            mem_total_bytes=64 * 1024**3,
            tools=(),
            swap_in_kb_s=0.0,
            swap_out_kb_s=0.0,
            cpu_psi_avg60=1.0,
            io_psi_avg60=2.0,
        )


pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("host_capacity_overlay")]


def judge(
    *, load: float, cpu: float | None, io: float | None
) -> ModelHostCapacityVerdict:
    return HandlerHostCapacity().handle(
        ModelHostCapacityRequest(
            reading=ModelHostCapacityReading(
                host="h1",
                logical_cores=32,
                mem_total_gb=64.0,
                mem_avail_gb=48.0,
                load_one_minute=load,
                running_lanes=0,
                swap_in_kb_s=0.0,
                swap_out_kb_s=0.0,
                cpu_psi_avg60=cpu,
                io_psi_avg60=io,
            ),
            limits=load_host_capacity_limits(),
        )
    )


def test_slot_room_from_pressure_ignores_a_high_load_average() -> None:
    v = judge(load=31.9, cpu=0.0, io=1.0)
    assert v.cpu_headroom_slots == 16
    assert v.free_slots > 1


def test_slot_room_from_pressure_shrinks_as_cpu_pressure_nears_its_bar() -> None:
    limits = load_host_capacity_limits()
    half = judge(load=2.0, cpu=limits.max_cpu_psi / 2, io=1.0)
    assert half.cpu_headroom_slots == 8
    at_bar = judge(load=2.0, cpu=limits.max_cpu_psi, io=1.0)
    assert at_bar.cpu_headroom_slots == 0
    assert at_bar.admitted


def test_slot_room_without_pressure_still_counts_from_load() -> None:
    v = judge(load=6.0, cpu=None, io=None)
    assert v.cpu_headroom_slots == 13


def test_slot_room_from_pressure_advertised_record_names_the_pressure_limits() -> None:
    limits = load_host_capacity_limits()
    advertiser = HandlerHostCapacityAdvertiseEffect(
        reader=_Reader(), watermark=lambda _host: ()
    )
    ad = advertiser.handle(ModelHostCapacityProbeRequest(host_name="h1", max_units=3))
    assert (
        f"psi_cpu/io=1.0/2.0 swap_kb_s_in/out=0/0 admitted=true "
        f"psi_bar_cpu/io={limits.max_cpu_psi:g}/{limits.max_io_psi:g} workers=3"
    ) in ad.slot_cap_record
