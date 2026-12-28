# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Registry units that carry an ExecCondition line.

Units job-log-filler-systemd and landing-join-j8-systemd must render with the line
'ExecCondition=/usr/bin/systemctl --user -q is-active onex-pr-watcher-serve.service'.
A control unit (overlay-store-refresh-systemd) must not contain that line.

review-gate-context-probe-systemd starts while the state file it reads carries a
last_tick under the declared age, and only the one host named by watcher_serve_host
installs it. Its rendered condition reads that state file and is run here.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_review_gate_context_orchestrator.runtime_review_gate_context_sweep import (
    main,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)
from tests.unit.nodes.node_review_gate_context_orchestrator.test_review_gate_context_main import (
    _env,
)

pytestmark = pytest.mark.unit

EXEC_CONDITION_LINE = (
    "ExecCondition=/usr/bin/systemctl --user -q is-active onex-pr-watcher-serve.service"
)

CONDITION_UNITS = (
    "job-log-filler-systemd",
    "landing-join-j8-systemd",
)

CONTROL_UNIT = "overlay-store-refresh-systemd"


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


@pytest.mark.parametrize("unit_name", CONDITION_UNITS)
def test_unit_renders_with_exec_condition_line(tmp_path: Path, unit_name: str) -> None:
    """Each condition unit must contain the ExecCondition line in its rendered systemd service."""
    unit = load_units()[unit_name]
    service, _timer = HandlerRegistryUnits(base.Recorder()).render_systemd(
        base.request(
            tmp_path,
            unit=unit_name,
            path_overrides={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "skill_roots")},
        ),
        unit,
        tmp_path / "registry",
        "/usr/bin/uv",
        base.LINUX_PYTHON,
    )
    assert EXEC_CONDITION_LINE in service


def test_control_unit_does_not_render_exec_condition_line(
    tmp_path: Path,
) -> None:
    """The control unit overlay-store-refresh-systemd must not contain the ExecCondition line."""
    unit = load_units()[CONTROL_UNIT]
    service, _timer = HandlerRegistryUnits(base.Recorder()).render_systemd(
        base.request(tmp_path, unit=CONTROL_UNIT),
        unit,
        tmp_path / "registry",
        "/usr/bin/uv",
        base.LINUX_PYTHON,
    )
    assert EXEC_CONDITION_LINE not in service


PROBE_UNIT = "review-gate-context-probe-systemd"


def render_probe(tmp_path: Path) -> str:
    service, _timer = HandlerRegistryUnits(base.Recorder()).render_systemd(
        base.request(
            tmp_path,
            unit=PROBE_UNIT,
            host_name="host-a",
            watcher_serve_host="host-a",
            path_overrides={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "skill_roots")},
        ),
        load_units()[PROBE_UNIT],
        tmp_path / "registry",
        "/usr/bin/uv",
        sys.executable,
    )
    return service


def start_condition(service: str) -> int:
    """Run the rendered ExecCondition: 0 is a start, 1 to 254 a skipped start."""
    (line,) = [
        row.removeprefix("ExecCondition=")
        for row in service.splitlines()
        if row.startswith("ExecCondition=")
    ]
    return subprocess.run(shlex.split(line), check=False).returncode


def write_state(tmp_path: Path, age: int) -> None:
    """The PR state file, with last_tick age seconds old."""
    root = Path(base.request(tmp_path, unit=PROBE_UNIT).registry_root)
    path = root / ".claude_scratch" / "pr-watcher" / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC) - timedelta(seconds=age)
    path.write_text(
        json.dumps({"last_tick": stamp.strftime("%Y-%m-%dT%H:%M:%SZ")}),
        encoding="utf-8",
    )


@pytest.mark.parametrize("age", [900, 480])
def test_probe_skips_when_state_is_stale(tmp_path: Path, age: int) -> None:
    write_state(tmp_path, age)
    assert 1 <= start_condition(render_probe(tmp_path)) <= 254


def test_probe_skips_when_state_is_missing(tmp_path: Path) -> None:
    assert 1 <= start_condition(render_probe(tmp_path)) <= 254


def test_probe_starts_on_the_writing_host_and_its_last_result_is_ok(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    write_state(tmp_path, 60)
    service = render_probe(tmp_path)
    assert start_condition(service) == 0

    _env(monkeypatch, tmp_path, clean=True, tick=datetime.now(UTC))
    (exec_start,) = [
        row for row in service.splitlines() if row.startswith("ExecStart=")
    ]
    argv = shlex.split(exec_start.removeprefix("ExecStart="))
    assert main(argv[argv.index("-m") + 2 :]) == 0
    evidence = Path(argv[argv.index("--state-dir") + 1]) / "last-run.json"
    result = json.loads(evidence.read_text(encoding="utf-8"))
    assert result["ok"]
    assert result["heads"] > 0
