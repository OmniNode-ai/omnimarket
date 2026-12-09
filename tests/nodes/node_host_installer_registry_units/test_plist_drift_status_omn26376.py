# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: a launchd unit's status compares its installed plist with the render (OMN-26376).

Two Mac units kept naming a venv console script the 2026-12-08 venv rebuild removed, and the status read only the load state and
the heartbeat, so it passed. The status now prints one ``PLIST`` line, fails when the plist file is missing, and fails when the
installed first executable or any installed environment value differs from what the installer renders today.
"""

from __future__ import annotations

import plistlib
import shutil
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    BREW_PYTHON,
    UNIT,
    Recorder,
    make_checkout,
    request,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def brew_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.interpreter_present",
        lambda path: path == BREW_PYTHON,
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def installed_plist(tmp_path: Path) -> tuple[Path, Path]:
    """Install the unit through the handler so the plist on disk is the render; return the plist and the branch."""
    branch = tmp_path / "branch"
    revision = make_checkout(branch)
    done = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            mode="install",
            project_path=str(branch),
            expected_revision=revision,
        )
    )
    assert done.status == "success", done.stderr
    label = str(load_units()[UNIT]["label"])
    plist = tmp_path / "home" / "Library/LaunchAgents" / f"{label}.plist"
    assert plist.exists()
    heartbeat = tmp_path / "home" / str(load_units()[UNIT]["evidence_file"])
    heartbeat.parent.mkdir(parents=True, exist_ok=True)
    heartbeat.write_text("{}\n", encoding="utf-8")
    return plist, branch


def read_status(tmp_path: Path, branch: Path) -> tuple[str, str]:
    result = HandlerRegistryUnits(Recorder()).handle(
        request(tmp_path, mode="status", project_path=str(branch))
    )
    return result.status, result.stdout


def test_golden_status_reads_in_sync_when_the_installed_plist_equals_the_render(
    tmp_path: Path,
) -> None:
    _plist, branch = installed_plist(tmp_path)
    status, out = read_status(tmp_path, branch)
    assert status == "success", out
    assert "PLIST IN SYNC" in out


def test_status_fails_when_the_plist_file_is_missing(tmp_path: Path) -> None:
    plist, branch = installed_plist(tmp_path)
    plist.unlink()
    status, out = read_status(tmp_path, branch)
    assert status == "failure"
    assert "PLIST MISSING" in out


def test_status_fails_when_the_installed_first_executable_differs(
    tmp_path: Path,
) -> None:
    plist, branch = installed_plist(tmp_path)
    loaded = plistlib.loads(plist.read_bytes())
    loaded["ProgramArguments"][0] = "/r/.onex-dispatch-venv/bin/onex"
    plist.write_bytes(plistlib.dumps(loaded))
    status, out = read_status(tmp_path, branch)
    assert status == "failure"
    assert "PLIST DIFFERS FROM RENDER" in out
    assert "installed first executable: /r/.onex-dispatch-venv/bin/onex" in out


def test_status_fails_when_an_installed_environment_value_differs(
    tmp_path: Path,
) -> None:
    plist, branch = installed_plist(tmp_path)
    loaded = plistlib.loads(plist.read_bytes())
    loaded["EnvironmentVariables"]["OMNI_HOME"] = "/stale/root"
    loaded["EnvironmentVariables"]["INSTALLED_ONLY"] = "x"
    plist.write_bytes(plistlib.dumps(loaded))
    status, out = read_status(tmp_path, branch)
    assert status == "failure"
    assert "PLIST DIFFERS FROM RENDER" in out
    assert "env OMNI_HOME: installed=/stale/root" in out
    assert "env INSTALLED_ONLY: installed=x rendered=<absent>" in out
