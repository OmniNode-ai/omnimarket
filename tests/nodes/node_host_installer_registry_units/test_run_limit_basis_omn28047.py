# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each of the five units declares its run limit with the measurement behind it, and no limit is under its tick's own bounds (OMN-28047).

The basis is written beside the limit in the contract that declares the limit: ``longest_run_s`` (the longest finished run read),
``finished_runs`` (the sample size), ``margin`` (the factor the limit clears over that run) and ``measured`` (where and when it
was read). ``limit_cuts_runs`` says whether any host still ends runs on the limit, so a maximum read under that limit is not
taken for the need. The bounds are read from what each tick declares about itself, never restated here.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_host_mirror_settings import (
    ModelHostMirrorSettings,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"


def _contract(node: str) -> dict[str, Any]:
    document: dict[str, Any] = yaml.safe_load(
        (NODES / node / "contract.yaml").read_text()
    )
    return document


def _registry_unit(unit: str) -> tuple[int, dict[str, Any]]:
    schedule = _contract("node_host_installer_registry_units")["units"][unit][
        "schedule"
    ]
    return schedule["run_timeout_s"], schedule["run_limit_basis"]


def _node_timeout_s(node: str) -> float:
    return float(_contract(node)["descriptor"]["timeout_ms"]) / 1000


def _mirror_bound() -> float:
    delivery = _contract("node_work_ledger_host_mirror_effect")["delivery"]
    return float(
        ModelHostMirrorSettings().read_timeout_seconds
        + delivery["tick_start_allowance_seconds"]
    )


def _watermark() -> tuple[int, dict[str, Any]]:
    contract = _contract("node_lab_disk_watermark_effect")
    return (
        contract["schedule"]["cadence"]["timeout_start_seconds"],
        contract["run_limit_basis"],
    )


def _watermark_bound() -> float:
    """The class scan's share of the start timeout, then the two docker reads at the bound the overlay example declares."""
    schedule = _contract("node_lab_disk_watermark_effect")["schedule"]["cadence"]
    overlay = yaml.safe_load(
        (NODES / "node_lab_disk_watermark_effect/overlay.example.yaml").read_text()
    )
    docker = overlay["hosts"][0]["docker"]["timeout_seconds"]
    return float(
        schedule["scan_budget_percent"] / 100 * schedule["timeout_start_seconds"]
        + 2 * docker
    )


def _reading() -> tuple[int, dict[str, Any]]:
    contract = _contract("node_reading_writer_effect")
    return contract["schedule"]["timeout_seconds"], contract["run_limit_basis"]


# unit label: (declared limit and its basis, the tick's own declared bound in seconds)
UNITS: dict[
    str, tuple[Callable[[], tuple[int, dict[str, Any]]], Callable[[], float]]
] = {
    "onex-ledger-host-mirror": (
        lambda: _registry_unit("ledger-host-mirror-systemd"),
        _mirror_bound,
    ),
    "onex-lane-host-pool-snapshot": (
        lambda: _registry_unit("lane-host-pool-snapshot-systemd"),
        lambda: _node_timeout_s("node_lane_host_pool_snapshot_effect"),
    ),
    "onex-host-drift-owner-dispatch": (
        lambda: _registry_unit("host-drift-owner-dispatch-systemd"),
        lambda: _node_timeout_s("node_host_drift_owner_dispatch_effect"),
    ),
    "onex-disk-watermark": (_watermark, _watermark_bound),
    "onex-reading-hourly": (
        _reading,
        lambda: _node_timeout_s("node_reading_writer_effect"),
    ),
}


def _assert_limit_holds(
    unit: str, limit: float, basis: dict[str, Any], bound: float
) -> None:
    assert limit >= bound, (
        f"{unit} limits a run to {limit} s, under its tick's own declared bound {bound} s"
    )
    need = math.ceil(basis["longest_run_s"] * basis["margin"])
    assert limit >= need, (
        f"{unit} limits a run to {limit} s, under the longest measured run {basis['longest_run_s']} s "
        f"with margin {basis['margin']} ({need} s)"
    )


@pytest.mark.parametrize("unit", sorted(UNITS))
def test_run_limit_basis(unit: str) -> None:
    declared, bound = UNITS[unit]
    limit, basis = declared()
    assert basis["finished_runs"] >= 20
    assert basis["margin"] >= 1.0
    assert basis["measured"].strip()
    assert isinstance(basis["limit_cuts_runs"], bool)
    _assert_limit_holds(unit, limit, basis, bound())


@pytest.mark.parametrize("unit", sorted(UNITS))
def test_run_limit_basis_refuses_a_limit_under_the_ticks_bound(unit: str) -> None:
    declared, bound = UNITS[unit]
    _limit, basis = declared()
    with pytest.raises(AssertionError, match="declared bound"):
        _assert_limit_holds(unit, bound() - 1, basis, bound())


def test_rsd_arm_outcomes_run_limit() -> None:
    """The daily RSD report unit declares its limit at 1.5 times its longest finished run or more.

    It is not in ``UNITS``: it runs once a day, so its sample is under the 20 runs those units are held to.
    """
    limit, basis = _registry_unit("rsd-arm-outcomes-systemd")
    assert basis["longest_run_s"] == 535
    assert basis["finished_runs"] == 12
    assert basis["margin"] >= 1.5
    assert basis["limit_cuts_runs"] is True
    assert basis["measured"].strip()
    _assert_limit_holds(
        "onex-rsd-arm-outcomes",
        limit,
        basis,
        _node_timeout_s("node_rsd_arm_outcomes_compute"),
    )
