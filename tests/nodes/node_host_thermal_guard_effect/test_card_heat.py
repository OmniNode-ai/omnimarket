# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stop level acts on the part that is hot, and the heat reaches the alarm path (OMN-24562).

Measured 2026-12-25: a graphics card that ran only the model server passed the stop threshold and every lane job on the host
was cut. No lane job was on the card, so the cut removed no heat.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_thermal_guard_effect.adapters import (
    HostLaneCutter,
    HostThermalSensors,
)
from omnimarket.nodes.node_host_thermal_guard_effect.models import ModelCardProcess

from .conftest import Rig

pytestmark = pytest.mark.unit

SERVER = ModelCardProcess(pid=501, name="model-server")


def test_a_hot_card_cuts_only_what_holds_the_card(rig: Rig) -> None:
    rig.sensors_on_card = (SERVER,)
    result = rig.run(91.0, gpu=True)
    assert rig.cutter.only == [frozenset({501})]
    assert result.ok, result.errors


def test_a_hot_processor_still_cuts_every_lane(rig: Rig) -> None:
    rig.run(91.0)
    assert rig.cutter.only == [None]


def test_a_hot_card_whose_processes_cannot_be_read_cuts_nothing_and_says_so(
    rig: Rig,
) -> None:
    rig.sensors_on_card = None
    result = rig.run(91.0, gpu=True)
    assert rig.cutter.only == []
    assert not result.ok
    assert result.errors[0][0] == "card_processes_unreadable"


def test_the_stop_level_raises_the_alarm_naming_the_part_and_what_holds_it(
    rig: Rig,
) -> None:
    rig.sensors_on_card = (SERVER,)
    rig.run(91.0, gpu=True)
    [(host, detail)] = rig.alarm.raises
    assert host == "lab-a"
    assert "graphics card" in detail
    assert "model-server" in detail
    assert rig.alarm.clears == []


def test_the_alarm_is_cleared_once_the_hold_is_released(rig: Rig) -> None:
    rig.run(91.0, gpu=True)
    rig.run(60.0, gpu=True, after_s=rig.overlay.min_hold_s + 1)
    rig.run(60.0, gpu=True, after_s=60)
    assert len(rig.alarm.clears) == 1


def test_an_alarm_that_is_not_delivered_is_a_typed_error(rig: Rig) -> None:
    rig.alarm.failure = "channel refused"
    result = rig.run(91.0, gpu=True)
    assert not result.ok
    assert ("alarm_not_delivered", "channel refused") in result.errors


def test_the_cutter_stops_only_the_scope_that_holds_a_named_process(
    tmp_path: Path,
) -> None:
    for pid, scope in ((7, "onexlane-a.scope"), (8, "onexlane-b.scope")):
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "cgroup").write_text(f"0::/user.slice/{scope}\n")
    calls: list[list[str]] = []

    def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        out = "onexlane-a.scope x\nonexlane-b.scope x\n" if "list-units" in argv else ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    cutter = HostLaneCutter("onexlane-*", "TAG", run, tmp_path, lambda _s: None)
    assert cutter.cut(frozenset({8})) == ("onexlane-b.scope",)
    assert cutter.cut(frozenset({999})) == ()
    assert [c[-1] for c in calls if "stop" in c] == ["onexlane-b.scope"]


def test_the_sensors_name_only_the_processes_of_the_hot_card(tmp_path: Path) -> None:
    def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        query = argv[1]
        out = (
            "GPU-a, 91\nGPU-b, 40\n"
            if query.startswith("--query-gpu=")
            else "GPU-a, 11, /opt/x/model-server\nGPU-b, 12, other\n"
        )
        return subprocess.CompletedProcess(argv, 0, out, "")

    sensors = HostThermalSensors(tmp_path, run)
    assert sensors.card_processes(90.0) == (ModelCardProcess(11, "model-server"),)
