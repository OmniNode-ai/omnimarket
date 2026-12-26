# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An install retires the hand-installed timer it replaces, and an uninstall enables it again (OMN-24562)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    make_checkout,
    request,
)

pytestmark = pytest.mark.unit

UNIT = "host-thermal-guard-systemd"
HANDLER = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"
LINUX_PYTHON = "/usr/bin/python3.12"
OLD = "example-old-guard"


class Systemd:
    """Git runs for real; every systemctl and uv call is recorded and succeeds."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if Path(argv[0]).name == "git":
            return subprocess.run(argv, capture_output=True, text=True, check=False)
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{HANDLER}.interpreter_present", lambda path: path == LINUX_PYTHON
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def test_the_install_disables_the_old_timer_and_the_uninstall_enables_it_again(
    tmp_path: Path,
) -> None:
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=load_units()[UNIT]["entry_file"])
    old = tmp_path / "home" / ".config/systemd/user" / f"{OLD}.timer"
    old.parent.mkdir(parents=True)
    old.write_text("[Timer]\n", encoding="utf-8")
    systemd = Systemd()
    handler = HandlerRegistryUnits(systemd)
    fields = {
        "unit": UNIT,
        "project_path": str(branch),
        "expected_revision": revision,
        "ledger_host_name": "host-a",
    }

    installed = handler.handle(
        request(tmp_path, mode="install", retire_unit=OLD, **fields)
    )

    assert installed.status == "success", installed.stderr
    assert ["systemctl", "--user", "disable", "--now", f"{OLD}.timer"] in systemd.calls
    assert old.exists()
    assert json.loads(Path(installed.record).read_text())["retired_unit"] == OLD

    removed = handler.handle(request(tmp_path, mode="uninstall", **fields))

    assert removed.status == "success", removed.stderr
    assert ["systemctl", "--user", "enable", "--now", f"{OLD}.timer"] in systemd.calls


def test_a_retired_name_with_no_timer_installs_nothing(tmp_path: Path) -> None:
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=load_units()[UNIT]["entry_file"])
    result = HandlerRegistryUnits(Systemd()).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="install",
            retire_unit=OLD,
            project_path=str(branch),
            expected_revision=revision,
            ledger_host_name="host-a",
        )
    )
    assert result.status == "failure"
    assert "nothing was installed" in result.stderr
