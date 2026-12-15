# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Host capacity judges a host by measured CPU and I/O pressure when the reading carries it (OMN-24927).

At 2026-12-14T21:04Z to 21:15Z the lane host pool snapshot read zero free slots on every lab host
(``capacity: load1 ... per core > 0.25``) while the remote-lane runner admitted lanes on two of the same
hosts: the runner judges by PSI ``some`` avg60 and uses load per core only when pressure is unread.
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

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("host_capacity_overlay")]

HIGH_LOAD = 20.0  # 0.625 per core on 32 cores, over the 0.25 bar
LOW_LOAD = 2.0


def judge(
    *, load: float, cpu: float | None, io: float | None
) -> ModelHostCapacityVerdict:
    return HandlerHostCapacity().handle(
        ModelHostCapacityRequest(
            reading=ModelHostCapacityReading(
                host="pool-host",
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


def test_pressure_low_with_load_high_admits() -> None:
    v = judge(load=HIGH_LOAD, cpu=3.0, io=5.0)
    assert v.admitted
    assert v.refusals == ()
    assert v.free_slots >= 1


def test_pressure_high_refuses_even_with_load_low() -> None:
    cpu = judge(load=LOW_LOAD, cpu=95.0, io=5.0)
    assert not cpu.admitted
    assert cpu.free_slots == 0
    assert any("CPU pressure" in r for r in cpu.refusals)
    io = judge(load=LOW_LOAD, cpu=3.0, io=90.0)
    assert not io.admitted
    assert io.free_slots == 0
    assert any("IO pressure" in r for r in io.refusals)


def test_pressure_unread_with_load_high_refuses() -> None:
    v = judge(load=HIGH_LOAD, cpu=None, io=None)
    assert not v.admitted
    assert v.free_slots == 0
    assert any("per core" in r for r in v.refusals)


def test_pressure_unread_with_load_low_admits() -> None:
    v = judge(load=LOW_LOAD, cpu=None, io=None)
    assert v.admitted
    assert v.free_slots >= 1


def test_one_pressure_file_unread_falls_back_to_load() -> None:
    assert not judge(load=HIGH_LOAD, cpu=3.0, io=None).admitted
    assert judge(load=LOW_LOAD, cpu=3.0, io=None).admitted


def test_producer_reads_psi_avg60_and_none_when_absent(tmp_path: object) -> None:
    from pathlib import Path

    from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
        read_psi_avg60,
    )

    root = Path(str(tmp_path))
    (root / "cpu").write_text(
        "some avg10=0.00 avg60=3.07 avg300=1.00 total=1\nfull avg10=0.00 avg60=9.00 avg300=0.00 total=0\n"
    )
    assert read_psi_avg60("cpu", root) == 3.07
    assert read_psi_avg60("io", root) is None
