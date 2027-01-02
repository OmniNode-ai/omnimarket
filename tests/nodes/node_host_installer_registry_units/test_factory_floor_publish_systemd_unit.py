# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The factory floor publisher installs on a Linux lab host as a systemd timer, not only as a Mac launchd job.

With a launchd declaration alone, no lab host could run the publisher, so the served record stopped when the
Mac job stopped.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    for_host_platform,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    plist_of,
    real_run,
    request,
)

pytestmark = pytest.mark.unit

HANDLER = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"
UNIT = "factory-floor-publish"
LABEL = "onex-factory-floor-publish"


def test_linux_host_renders_the_publisher_as_a_five_minute_systemd_timer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(f"{HANDLER}.interpreter_present", lambda _path: True)
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    calls: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        answers = {"HEAD": "c" * 40, "-u": "501", "-un": "fixture-user"}
        return subprocess.CompletedProcess(
            argv, 0, answers.get(argv[-1], "") + "\n", ""
        )

    result = HandlerRegistryUnits(run).handle(
        ModelRegistryUnitsRequest(
            unit=UNIT,
            mode="install",
            home=str(tmp_path / "home"),
            registry_root=str(tmp_path / "omni"),
            workspace_config_root=str(tmp_path / "ws"),
            marketplace_root=str(tmp_path / "market"),
            plans_path=str(tmp_path / "plans"),
            runtime_ssh_host="lab-user@runtime.example.test",
            ledger_host_name="h1",
            path_overrides={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots")},
        )
    )

    assert result.exit_code == 0, result.stderr
    assert [call for call in calls if call[0] == "launchctl"] == []
    unit_dir = tmp_path / "home/.config/systemd/user"
    service = (unit_dir / f"{LABEL}.service").read_text(encoding="utf-8")
    timer = (unit_dir / f"{LABEL}.timer").read_text(encoding="utf-8")
    assert '"-m" "omnimarket.nodes.node_factory_floor_publish_effect"' in service
    assert "TimeoutStartSec=900" in service
    assert "OnUnitActiveSec=300" in timer
    record = json.loads(Path(result.record).read_text(encoding="utf-8"))
    assert record["platform"] == "systemd"


def test_canary_tick_reads_the_registry_home_on_both_platforms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = HandlerRegistryUnits(real_run)
    req = request(
        tmp_path,
        unit="page-status-canary",
        registry_root=str(tmp_path / "registry home"),
    )
    unit = handler.units[req.unit]
    args = ["--home", req.registry_root, "--publish-canary"]
    job = plist_of(handler.render(req, unit, tmp_path, "uv", "python"))
    assert job["ProgramArguments"][-4:] == [unit["module"], *args]
    assert job["StartInterval"] == 300
    assert job["RunAtLoad"] is False
    assert job["ProgramArguments"][3] == "60"

    monkeypatch.setattr(sys, "platform", "linux")
    service, timer = handler.render_systemd(
        req, for_host_platform(unit), tmp_path, "uv", "python"
    )
    assert (
        f'"-m" "{unit["module"]}" "--home" "{req.registry_root}" "--publish-canary"'
        in service
    )
    assert "TimeoutStartSec=60" in service
    assert "OnUnitActiveSec=300" in timer
    assert "OnActiveSec=" not in timer


def test_process_health_has_no_tick_arguments_on_either_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = HandlerRegistryUnits(real_run)
    req = request(tmp_path, unit="process-health", ledger_read_command=sys.executable)
    unit = handler.units[req.unit]
    assert handler.tick_arguments(req, unit) == []
    job = plist_of(handler.render(req, unit, tmp_path, "uv", "python"))
    assert job["ProgramArguments"][-2:] == ["-m", unit["module"]]
    assert job["StartInterval"] == 900
    assert job["RunAtLoad"] is True
    assert job["ProgramArguments"][3] == "600"
    env = job["EnvironmentVariables"]
    assert env["OMNI_HOME"] == env["OMNIBASE_PATH"] == req.registry_root
    assert env["ONEX_STATE_DIR"] == f"{req.registry_root}/.onex_state"
    assert env["ONEX_WORKSPACE_CONFIG_ROOT"] == req.workspace_config_root
    assert env["ONEX_LEDGER_BUS_READ_COMMAND"] == sys.executable
    assert env["ONEX_CLI_SHOW_ALL_COMMANDS"] == "1"
    assert env["LANDING_STATE_DIR"] == f"{req.home}/.local/state/omni/landing"

    monkeypatch.setattr(sys, "platform", "linux")
    service, timer = handler.render_systemd(
        req, for_host_platform(unit), tmp_path, "uv", "python"
    )
    command = next(
        line for line in service.splitlines() if line.startswith("ExecStart=")
    )
    assert command.rstrip().endswith(f'"-m" "{unit["module"]}"')
    assert "TimeoutStartSec=600" in service
    assert "OnUnitActiveSec=900" in timer
    assert "OnActiveSec=1s" in timer
