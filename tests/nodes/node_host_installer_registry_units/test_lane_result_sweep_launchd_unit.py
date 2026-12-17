# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane result sweep is also a declared launchd unit, for a macOS lab host whose registry root is on an external volume (OMN-24262)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_log_directory import (
    BREW_PYTHON,
    render,
)


@pytest.fixture(autouse=True)
def brew_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.interpreter_present",
        lambda path: path == BREW_PYTHON,
    )


SWEEP = "lane-result-sweep"
SWEEP_ENTRY = "src/omnimarket/nodes/node_lane_result_sweep_effect/runtime_lane_result_sweep_tick.py"
OVERRIDES = {"LAB_WORK_HOST_NAME": "host-a"}


def test_the_launchd_unit_declares_a_run_limit_under_its_interval() -> None:
    declared = load_units()[SWEEP]
    assert declared["platform"] == "launchd"
    assert 0 < declared["run_timeout_s"] <= declared["schedule"]["start_interval"]


def test_golden_the_job_stands_in_the_home_and_runs_the_tick_module(
    tmp_path: Path,
) -> None:
    plist = render(
        tmp_path,
        SWEEP,
        SWEEP_ENTRY,
        path_overrides={
            "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "ovl"),
            **OVERRIDES,
        },
    )
    job_root = str(tmp_path / "home/.local/state/omni/lane-result-sweep")
    arguments = plist["ProgramArguments"]
    assert plist["WorkingDirectory"] == job_root
    assert plist["EnvironmentVariables"]["OMNI_HOME"] == job_root
    assert plist["EnvironmentVariables"]["LAB_WORK_HOST_NAME"] == "host-a"
    assert "ONEX_SKILL_OVERLAY_ROOTS" in plist["EnvironmentVariables"]
    assert arguments[arguments.index("-m") + 1] == (
        "omnimarket.nodes.node_lane_result_sweep_effect.runtime_lane_result_sweep_tick"
    )
    assert plist["StartInterval"] == 300
