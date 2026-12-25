# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the host retention uv cache launchd unit, the Mac form of the systemd unit."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    BREW_PYTHON,
    Recorder,
    make_checkout,
    plist_of,
    request,
)

pytestmark = pytest.mark.unit

HANDLER = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"
UNIT = "host-retention-uv-cache-launchd"
SYSTEMD_UNIT = "host-retention-uv-cache-systemd"
MODULE = (
    "omnimarket.nodes.node_host_retention_effect.runtime_host_retention_uv_cache_tick"
)
ENTRY = "src/omnimarket/nodes/node_host_retention_effect/runtime_host_retention_uv_cache_tick.py"
ONE_DAY = 86400
CREDENTIAL_NAME = re.compile(
    r"TOKEN|SECRET|PASSWORD|CREDENTIAL|API_KEY|PRIVATE_KEY", re.I
)


@pytest.fixture(autouse=True)
def brew_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{HANDLER}.interpreter_present", lambda path: path == BREW_PYTHON
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def test_golden_the_unit_declares_the_uv_cache_only_tick_where_the_systemd_unit_runs_the_shared_one() -> (
    None
):
    units = load_units()
    unit = units[UNIT]
    systemd = units[SYSTEMD_UNIT]
    assert unit["platform"] == "launchd"
    assert unit["module"] == MODULE
    assert unit["entry_file"] == ENTRY
    assert systemd["module"].endswith(".runtime_host_retention_tick")
    assert (Path(__file__).parents[3] / ENTRY).is_file()
    assert unit["probe_argv"] == ["--probe"]
    for field in (
        "environment",
        "environment_inputs",
        "required_environment_inputs",
        "directory_environment_inputs",
        "environment_path_overrides",
        "environment_refuse_worktree_paths",
        "evidence_file",
        "state_directory",
    ):
        assert unit[field] == systemd[field], field
    assert unit["environment"]["ONEX_SKILL_OVERLAY_ROOTS"] == "{overlays_root}"
    assert unit["environment_inputs"] == {
        "ONEX_HOST_NAME": "ledger_host_name",
        "ONEX_RETENTION_ARCHIVE_ROOT": "retention_archive_root",
    }
    assert unit["run_timeout_s"] == systemd["schedule"]["run_timeout_s"] == 3600
    assert not CREDENTIAL_NAME.search("\n".join(unit["environment"]))


def test_the_mac_cadence_is_daily_and_no_more_frequent_than_the_linux_unit() -> None:
    units = load_units()
    mac = units[UNIT]["schedule"]
    assert mac["start_interval"] == ONE_DAY
    assert mac["run_at_load"] is False
    assert mac["start_interval"] >= units[SYSTEMD_UNIT]["schedule"]["start_interval"]


def test_golden_the_rendered_agent_runs_the_tick_module_with_the_host_name(
    tmp_path: Path,
) -> None:
    unit = load_units()[UNIT]
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=unit["entry_file"])
    result = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="dry-run",
            project_path=str(branch),
            expected_revision=revision,
            ledger_host_name="h101",
            path_overrides={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots")},
        )
    )
    assert result.status == "success", result.stderr
    plist = plist_of(result.rendered)
    assert plist["Label"] == "ai.omninode.host-retention-uv-cache"
    assert plist["StartInterval"] == ONE_DAY
    assert plist["RunAtLoad"] is False
    args = plist["ProgramArguments"]
    assert args[args.index("-m") + 1] == MODULE
    assert args[args.index("--project") + 1] == str(branch)
    assert args[args.index("--omni-home") + 1] == str(tmp_path / "omni")
    assert args[args.index("--state-dir") + 1] == str(
        (tmp_path / "home" / unit["evidence_file"]).parent
    )
    assert str(unit["run_timeout_s"]) in args
    env = plist["EnvironmentVariables"]
    assert env["ONEX_HOST_NAME"] == "h101"
    assert env["ONEX_SKILL_OVERLAY_ROOTS"] == str(tmp_path / "roots")


def test_a_checkout_without_the_tick_entry_file_is_refused(tmp_path: Path) -> None:
    branch = tmp_path / "branch"
    make_checkout(branch, entry="src/omnimarket/nodes/other/__main__.py")
    result = HandlerRegistryUnits(Recorder()).handle(
        request(tmp_path, unit=UNIT, mode="install", project_path=str(branch))
    )
    assert result.status == "failure"
    assert "runtime_host_retention_uv_cache_tick.py" in result.stderr


def test_golden_the_job_and_its_logs_stand_under_the_home_not_the_registry_root(
    tmp_path: Path,
) -> None:
    """h101's registry root links to an external volume: launchd opens the logs before the job runs and cannot stand there, so
    the job ended with exit 78 (EX_CONFIG) and no log. The unit declares a log directory and a launchd root under the home, and the
    tick still reads the real registry root."""
    unit = load_units()[UNIT]
    assert unit["log_directory"] == ".local/state/omni/host-retention-uv-cache"
    assert unit["launchd_root"] == ".local/state/omni/host-retention-uv-cache"
    assert unit["tick_omni_home"] == "registry_root"
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=unit["entry_file"])
    result = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="dry-run",
            project_path=str(branch),
            expected_revision=revision,
            ledger_host_name="h101",
            path_overrides={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots")},
        )
    )
    assert result.status == "success", result.stderr
    plist = plist_of(result.rendered)
    logs = tmp_path / "home/.local/state/omni/host-retention-uv-cache"
    assert plist["StandardOutPath"] == str(logs / f"{UNIT}.out.log")
    assert plist["StandardErrorPath"] == str(logs / f"{UNIT}.err.log")
    assert plist["WorkingDirectory"] == str(logs)
    assert plist["EnvironmentVariables"]["OMNI_HOME"] == str(logs)
    args = plist["ProgramArguments"]
    assert args[args.index("--omni-home") + 1] == str(tmp_path / "omni")
