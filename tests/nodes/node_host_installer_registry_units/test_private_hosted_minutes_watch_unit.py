# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the private hosted minutes watch runs on a schedule (OMN-27659).

The watch node declared a command topic and no schedule, so nothing ran it. The unit runs its tick module every hour and at load; the
tick answers its probe, runs the node for the day before and writes the unit's heartbeat, which is the run line of the scheduled job.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_private_hosted_minutes_watch_effect import (
    runtime_private_hosted_minutes_watch_tick as tick,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    Recorder,
    make_checkout,
    request,
)

pytestmark = pytest.mark.unit

UNIT = "private-hosted-minutes-watch-systemd"
HANDLER = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"
NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_private_hosted_minutes_watch_effect"
)
REPO_SRC = Path(__file__).resolve().parents[3] / "src"


@pytest.fixture(autouse=True)
def python_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{HANDLER}.interpreter_present", lambda path: path == "/usr/bin/python3.12"
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def test_golden_the_node_contract_names_the_unit_that_runs_it() -> None:
    contract = yaml.safe_load((NODE / "contract.yaml").read_text())
    assert contract["runtime_dispatch"]["host_unit"] == {"unit": UNIT}
    unit = load_units()[UNIT]
    assert unit["kind"] == "registry_module_tick"
    assert unit["schedule"]["start_interval"] == 3600
    assert (
        unit["module"]
        == "omnimarket.nodes.node_private_hosted_minutes_watch_effect.runtime_private_hosted_minutes_watch_tick"
    )


def test_golden_the_unit_renders_with_the_module_and_no_alert_variable(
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
            ledger_host_name="host-a",
        )
    )
    assert result.status == "success", result.stderr
    assert unit["module"] in result.rendered
    assert "ONEX_ALERT_CHANNEL" not in result.rendered


def test_golden_the_tick_answers_its_probe_without_a_write(tmp_path: Path) -> None:
    unit = load_units()[UNIT]
    done = subprocess.run(
        [sys.executable, "-m", unit["module"], *unit["probe_argv"]],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO_SRC)},
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"status": "probe_ok"}
    assert list(tmp_path.iterdir()) == []


def test_golden_one_scheduled_run_leaves_the_run_line_with_the_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []

    class Handler:
        def handle(self, req: Any) -> Any:
            seen.append(req)
            return type(
                "R",
                (),
                {
                    "ledger_written": True,
                    "alert": "sent",
                    "day": req.day,
                    "private_month_minutes": 40001.0,
                    "included_minutes": 50000,
                },
            )()

    monkeypatch.setattr(tick, "build_handler", lambda: Handler())
    state = tmp_path / "unit-state"
    code = tick.main(["--omni-home", str(tmp_path), "--state-dir", str(state)])
    assert code == 0
    assert seen[0].day < datetime.now(UTC).date()
    line = json.loads((state / "last-run.json").read_text())
    assert line["exit_code"] == 0
    assert line["result"]["alert"] == "sent"
    assert line["result"]["private_month_minutes"] == 40001.0
