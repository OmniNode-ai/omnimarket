# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the daily report is a declared 21600-second systemd unit (OMN-27562)."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

pytestmark = pytest.mark.unit

UNIT = "daily-report-systemd"
LABEL = "onex-daily-report-tick"
MODULE = "omnimarket.nodes.node_daily_report_tick_effect.runtime_daily_report_tick"
ENTRY = (
    "src/omnimarket/nodes/node_daily_report_tick_effect/runtime_daily_report_tick.py"
)


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def test_daily_report_phase_unit_is_declared_and_its_module_exists() -> None:
    unit = load_units()[UNIT]
    assert unit["platform"] == "systemd"
    assert unit["label"] == LABEL
    assert unit["schedule"]["start_interval"] == 21600
    assert unit["schedule"]["run_at_load"] is True
    assert unit["schedule"]["run_timeout_s"] < unit["schedule"]["start_interval"]
    assert unit["module"] == MODULE
    assert unit["entry_file"] == ENTRY
    assert (Path(__file__).parents[3] / ENTRY).is_file()
    assert unit["probe_argv"] == ["--help"]
    assert importlib.import_module(MODULE).main is not None


def test_daily_report_phase_unit_install_renders_a_timer_running_the_module(
    tmp_path: Path,
) -> None:
    path = tmp_path / "branch"
    base.make_checkout(path)
    (path / ENTRY).parent.mkdir(parents=True, exist_ok=True)
    (path / ENTRY).write_text("print('tick')\n", encoding="utf-8")
    base._git(["git", "-C", str(path), "add", "-A"], check=True)
    base._git(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-q",
            "-m",
            "y",
        ],
        check=True,
    )
    revision = base._git(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    run = base.Recorder()
    result = HandlerRegistryUnits(run).handle(
        base.request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(path),
            expected_revision=revision,
            workspace_config_root=str(tmp_path / "config"),
            path_overrides={},
        )
    )
    assert result.status == "success", result.stderr
    unit_dir = tmp_path / "home" / ".config/systemd/user"
    assert "OnUnitActiveSec=21600" in (unit_dir / f"{LABEL}.timer").read_text(
        encoding="utf-8"
    )
    assert f'"-m" "{MODULE}"' in (unit_dir / f"{LABEL}.service").read_text(
        encoding="utf-8"
    )
    assert run.systemctl() == [
        ["daemon-reload"],
        ["enable", f"{LABEL}.timer"],
        ["restart", f"{LABEL}.timer"],
    ]
