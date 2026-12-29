# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Mac power units of node_host_installer_net_units (OMN-28118): keep a serving Mac awake, start it after power loss.

The fake below answers ``pmset`` from its own state and changes it only on a write made through ``sudo``. Every host
name is fixture input; the node holds none.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_installer_net_units.handlers.handler_net_units import (
    HandlerNetUnits,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_net_units import (
    ModelNetUnitsRequest,
    ModelNetUnitsResult,
)

SUDO = ["sudo", "-n"]
# unit kind -> (pmset write name, name `pmset -g` reports it under)
KINDS = {
    "mac-stay-awake": ("disablesleep", "SleepDisabled"),
    "mac-restart-after-power-loss": ("autorestart", "autorestart"),
}


class FakeMac:
    def __init__(
        self,
        reported: dict[str, int],
        *,
        sudo_ok: bool = True,
        takes_writes: bool = True,
    ) -> None:
        self.reported = dict(reported)
        self.sudo_ok = sudo_ok
        self.takes_writes = takes_writes
        self.writes: list[list[str]] = []
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        command = argv[len(SUDO) :] if argv[: len(SUDO)] == SUDO else argv
        assert Path(command[0]).name == "pmset", argv
        if command[1:] == ["-g"]:
            body = "".join(f" {k}\t\t{v}\n" for k, v in self.reported.items())
            return subprocess.CompletedProcess(
                argv, 0, "Currently in use:\n" + body, ""
            )
        if argv[: len(SUDO)] != SUDO:
            return subprocess.CompletedProcess(argv, 1, "", "must be run as root\n")
        if not self.sudo_ok:
            return subprocess.CompletedProcess(
                argv, 1, "", "sudo: a password is required\n"
            )
        assert command[1] == "-a", argv
        self.writes.append(command[2:])
        if self.takes_writes:
            key = "SleepDisabled" if command[2] == "disablesleep" else command[2]
            self.reported[key] = int(command[3])
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def overlay(tmp_path: Path) -> Path:
    document: dict[str, Any] = {
        "schema": "host_net_units.v1",
        "units": {
            kind: {"kind": kind, "platform": "darwin", "hosts": ["mac-a"]}
            for kind in KINDS
        },
    }
    path = tmp_path / "overlay"
    path.mkdir()
    (path / "units.yaml").write_text(yaml.safe_dump(document))
    return path


def run(
    mac: FakeMac,
    overlay: Path,
    unit: str,
    mode: str,
    *,
    host: str = "mac-a",
    system: str = "Darwin",
) -> ModelNetUnitsResult:
    node = HandlerNetUnits(run=mac, system=lambda: system, sudo=SUDO)
    return node.handle(
        ModelNetUnitsRequest.model_validate(
            {
                "unit": unit,
                "mode": mode,
                "host_name": host,
                "overlay_root": str(overlay),
            }
        )
    )


@pytest.mark.parametrize("unit", sorted(KINDS))
def test_dry_run_reports_the_setting_and_writes_nothing(
    overlay: Path, unit: str
) -> None:
    written, reported = KINDS[unit]
    mac = FakeMac({reported: 0})
    result = run(mac, overlay, unit, "dry-run")
    assert (result.status, result.changed) == ("success", True)
    assert f"{written} 1" in result.stdout
    assert mac.writes == []
    assert mac.reported == {reported: 0}


@pytest.mark.parametrize("unit", sorted(KINDS))
def test_install_sets_the_setting_reads_it_back_and_a_rerun_writes_nothing(
    overlay: Path, unit: str
) -> None:
    written, reported = KINDS[unit]
    mac = FakeMac({reported: 0})
    first = run(mac, overlay, unit, "install")
    assert (first.status, first.changed) == ("success", True)
    assert mac.writes == [[written, "1"]]
    assert mac.reported[reported] == 1
    again = run(mac, overlay, unit, "install")
    assert (again.status, again.changed) == ("success", False)
    assert mac.writes == [[written, "1"]]


def test_status_fails_until_the_setting_is_applied_and_uninstall_turns_it_off(
    overlay: Path,
) -> None:
    mac = FakeMac({"autorestart": 0})
    unit = "mac-restart-after-power-loss"
    assert run(mac, overlay, unit, "status").exit_code == 1
    run(mac, overlay, unit, "install")
    assert run(mac, overlay, unit, "status").exit_code == 0
    assert run(mac, overlay, unit, "uninstall").status == "success"
    assert mac.reported["autorestart"] == 0


def test_a_mac_that_reports_no_sleep_disabled_line_reads_as_not_applied(
    overlay: Path,
) -> None:
    mac = FakeMac({"sleep": 0})
    assert run(mac, overlay, "mac-stay-awake", "status").exit_code == 1
    assert run(mac, overlay, "mac-stay-awake", "install").status == "success"
    assert mac.writes == [["disablesleep", "1"]]


def test_a_setting_the_mac_does_not_report_is_refused_without_a_write(
    overlay: Path,
) -> None:
    mac = FakeMac({"sleep": 0})
    result = run(mac, overlay, "mac-restart-after-power-loss", "install")
    assert (result.status, result.reason) == ("refused", "setting-not-reported")
    assert mac.writes == []


def test_install_without_the_privilege_fails_and_names_the_command(
    overlay: Path,
) -> None:
    mac = FakeMac({"SleepDisabled": 0}, sudo_ok=False)
    result = run(mac, overlay, "mac-stay-awake", "install")
    assert (result.status, result.reason) == ("failure", "setting-write-failed")
    assert "sudo /usr/bin/pmset -a disablesleep 1" in result.stderr


def test_a_write_that_does_not_hold_is_a_failure(overlay: Path) -> None:
    mac = FakeMac({"SleepDisabled": 0}, takes_writes=False)
    result = run(mac, overlay, "mac-stay-awake", "install")
    assert (result.status, result.reason) == ("failure", "setting-not-applied")


@pytest.mark.parametrize("mode", ["dry-run", "install", "status", "uninstall"])
def test_a_host_the_unit_does_not_name_is_refused(overlay: Path, mode: str) -> None:
    mac = FakeMac({"SleepDisabled": 0})
    result = run(mac, overlay, "mac-stay-awake", mode, host="mac-b")
    assert (result.status, result.reason) == ("refused", "host-not-declared")
    assert mac.calls == []


def test_a_mac_unit_is_refused_on_a_linux_host(overlay: Path) -> None:
    mac = FakeMac({"SleepDisabled": 0})
    result = run(mac, overlay, "mac-stay-awake", "install", system="Linux")
    assert result.status == "refused"
    assert mac.calls == []


def test_uninstall_of_mac_stay_awake_sets_disablesleep_back_to_zero(
    overlay: Path,
) -> None:
    mac = FakeMac({"SleepDisabled": 0})
    run(mac, overlay, "mac-stay-awake", "install")
    result = run(mac, overlay, "mac-stay-awake", "uninstall")
    assert result.status == "success"
    assert mac.writes == [["disablesleep", "1"], ["disablesleep", "0"]]
    assert mac.reported["SleepDisabled"] == 0


def test_failed_power_settings_read_fails_uninstall_without_a_write(
    overlay: Path,
) -> None:
    class BrokenReadMac(FakeMac):
        def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
            if argv[-1] == "-g":
                return subprocess.CompletedProcess(argv, 1, "", "read broke\n")
            return super().__call__(argv)

    mac = BrokenReadMac({"SleepDisabled": 1})
    result = run(mac, overlay, "mac-stay-awake", "uninstall")
    assert result.status == "failure"
    assert "power settings unreadable" in result.stderr
    assert mac.writes == []


def test_linux_file_kind_declared_for_mac_is_refused_without_a_call(
    overlay: Path,
) -> None:
    path = overlay / "units.yaml"
    document = yaml.safe_load(path.read_text())
    document["units"]["linux-kind"] = {
        "kind": "sshd-dropin",
        "platform": "darwin",
        "hosts": ["mac-a"],
    }
    path.write_text(yaml.safe_dump(document))
    mac = FakeMac({"SleepDisabled": 0})
    result = run(mac, overlay, "linux-kind", "install")
    assert (result.status, result.reason) == ("refused", "kind-not-supported")
    assert mac.calls == []
