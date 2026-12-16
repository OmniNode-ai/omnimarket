# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the hourly secret reading is a declared systemd unit.

The reading is the secret-reading node's own declared schedule (its contract's ``schedule.unit_name``); this unit
installs it through the host installer so it may run from a branch checkout. The test checks the unit against the node's
contract (the seam), renders it, and shows the install refused without the host name its row needs.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_secret_reading_effect.handlers.schedule import (
    load_schedule,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

UNIT = "secret-reading"
MODULE = "omnimarket.nodes.node_secret_reading_effect.runtime_secret_reading_tick"
ENTRY = "src/omnimarket/nodes/node_secret_reading_effect/runtime_secret_reading_tick.py"

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def _checkout(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "branch"
    base.make_checkout(path)
    (path / ENTRY).parent.mkdir(parents=True, exist_ok=True)
    (path / ENTRY).write_text("print('secret-reading')\n", encoding="utf-8")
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
    return path, revision


def test_the_unit_is_the_nodes_own_declared_schedule() -> None:
    unit = load_units()[UNIT]
    schedule = load_schedule()
    # The seam with the node's contract and the automation liveness row: the same unit name, an hourly interval.
    assert unit["label"] == schedule.unit_name
    assert unit["schedule"]["start_interval"] == 3600
    assert unit["schedule"]["run_timeout_s"] == schedule.timeout_seconds
    assert unit["module"] == MODULE
    assert unit["entry_file"] == ENTRY
    assert unit["probe_argv"] == ["--probe"]
    assert unit["required_environment_inputs"] == ["ONEX_LEDGER_HOST_NAME"]
    # The ledger append finds the lane declaration table under this root; without it the row never lands.
    assert (
        unit["environment"]["ONEX_WORKSPACE_CONFIG_ROOT"] == "{workspace_config_root}"
    )
    node_dir = base.ROOT / "src/omnimarket/nodes/node_host_installer_registry_units"
    assert (node_dir / str(unit["template"])).is_file()
    assert (node_dir / str(unit["timer_template"])).is_file()
    assert (base.ROOT / ENTRY).is_file()


def test_dry_run_renders_an_hourly_timer_with_the_reading_environment(
    tmp_path: Path,
) -> None:
    path, revision = _checkout(tmp_path)
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=UNIT,
            mode="dry-run",
            project_path=str(path),
            expected_revision=revision,
            path_overrides={},
            workspace_config_root=str(tmp_path / "config-root"),
            ledger_host_name="example-host",
        )
    )
    assert result.status == "success", result.stderr
    exec_line = next(
        line for line in result.rendered.splitlines() if line.startswith("ExecStart=")
    )
    assert f'"-m" "{MODULE}"' in exec_line
    assert f'"--project" "{path}"' in exec_line
    assert "OnUnitActiveSec=3600" in result.rendered
    assert f"Unit={load_schedule().unit_name}.service" in result.rendered
    assert '"ONEX_LEDGER_HOST_NAME=example-host"' in result.rendered
    assert f'"ONEX_WORKSPACE_CONFIG_ROOT={tmp_path}/config-root"' in result.rendered
    # OMN-23497: the unit reads the host's own overlay document, never the default one (the Mac's join J5 document).
    assert (
        '"ONEX_SECRET_READING_OVERLAY_ID=node_secret_reading_effect_example-host"'
        in result.rendered
    )
    assert "__" not in result.rendered.replace("__init__", "")


def test_the_install_is_refused_without_the_host_name_the_row_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing control: with no host name the unit would end INDETERMINATE every tick, so it must not install."""
    monkeypatch.delenv("ONEX_LEDGER_HOST_NAME", raising=False)
    path, revision = _checkout(tmp_path)
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(path),
            expected_revision=revision,
            path_overrides={},
            workspace_config_root=str(tmp_path / "config-root"),
        )
    )
    assert result.status != "success"
    assert "ONEX_LEDGER_HOST_NAME" in result.stderr


def test_the_tick_probe_passes_with_a_readable_overlay_and_fails_without(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Known good: a readable overlay probes ok (exit 0). Known bad: an unreadable one is INDETERMINATE (exit 3)."""
    from omnimarket.nodes.node_secret_reading_effect import (
        runtime_secret_reading as reading,
    )
    from omnimarket.nodes.node_secret_reading_effect import (
        runtime_secret_reading_tick as tick,
    )

    monkeypatch.setattr(reading, "load_overlay", lambda: object())
    assert tick.main(["--probe", "--omni-home", "x", "--state-dir", "y"]) == 0
    assert "PROBE ok" in capsys.readouterr().out

    def unreadable() -> object:
        raise ValueError("no overlay")

    monkeypatch.setattr(reading, "load_overlay", unreadable)
    assert tick.main(["--probe"]) == 3
    assert "INDETERMINATE" in capsys.readouterr().err


def test_the_alarms_repair_command_names_a_unit_the_installer_declares() -> None:
    """AC4 seam: the installed-unit repair the alarm prints for the secret reading is `onex-host-install-units secret-reading`.

    Known bad: before this unit was declared the installer answered "secret-reading is not a unit of this node".
    """
    from datetime import datetime

    from omnimarket.nodes.node_silent_failure_alarm_compute.handlers.handler_running_vs_merged_alarm import (
        HandlerRunningVsMergedAlarm,
        request_from_fleet,
    )

    now = datetime.fromisoformat("2026-12-14T08:00:00+00:00")
    fleet = {
        "folded_at": "2026-12-14T08:00:00Z",
        "hosts": [
            {
                "host": "alpha",
                "open": [
                    {
                        "key": "installed-unit:secret-reading",
                        "kind": "installed-unit",
                        "observed": "unit-behind: install-record 306ebb98b6 differs from clone a974c83a6c in node paths",
                        "first_seen_at": "2026-12-14T06:00:00Z",
                        "verdict": "DRIFT",
                    }
                ],
            }
        ],
    }
    finding = (
        HandlerRunningVsMergedAlarm().handle(request_from_fleet(fleet, now)).findings[0]
    )
    assert f"onex-host-install-units {UNIT} --install" in str(finding)
    assert UNIT in load_units()
