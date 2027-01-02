# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the host disk writers unit."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    Recorder,
    make_checkout,
    request,
)

pytestmark = pytest.mark.unit

UNIT = "host-disk-writers-systemd"
HANDLER = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"
LINUX_PYTHON = "/usr/bin/python3.12"
REPO_SRC = Path(__file__).resolve().parents[3] / "src"


@pytest.fixture(autouse=True)
def python_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{HANDLER}.interpreter_present", lambda path: path == LINUX_PYTHON
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def test_unit_declares_systemd_every_host_and_sixty_second_interval() -> None:
    unit = load_units()[UNIT]
    assert unit["platform"] == "systemd"
    assert unit["schedule"]["start_interval"] == 60
    assert unit["hosts"] == ["every"]


def test_dry_run_renders_the_module_and_interval(tmp_path: Path) -> None:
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
            ledger_host_name="host-a",
        )
    )
    assert result.status == "success", result.stderr
    assert unit["module"] in result.rendered
    assert "OnUnitActiveSec=60" in result.rendered


def test_unit_module_answers_its_probe_without_a_write(tmp_path: Path) -> None:
    unit = load_units()[UNIT]
    done = subprocess.run(
        [sys.executable, "-m", unit["module"], "--probe"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={
            "PYTHONPATH": str(REPO_SRC),
            "HOME": str(tmp_path),
            "PATH": "/usr/bin:/bin",
        },
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "probe_ok" in done.stdout
    assert list(tmp_path.iterdir()) == []


def test_unit_entry_file_exists_in_the_repository() -> None:
    unit = load_units()[UNIT]
    assert (REPO_SRC.parent / unit["entry_file"]).is_file()
