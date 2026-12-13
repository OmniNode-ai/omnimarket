# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the topic provision apply unit (OMN-19998).

New contract topics must appear on a lane's broker with no hand run, so the provision apply carries a declared trigger: a host
timer unit that runs the apply every pass and at load. The unit must be declared in the registry, named by the node's contract,
render with the module, answer its probe without a write, and leave a heartbeat that records the apply's exit.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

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

UNIT = "topic-provision-apply-systemd"
NODE = "node_topic_provision_dry_run_effect"
HANDLER = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"
TICK = f"omnimarket.nodes.{NODE}.runtime_topic_provision_apply_tick"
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


def test_golden_the_unit_is_declared_as_a_timer_that_runs_the_apply_module() -> None:
    unit = load_units()[UNIT]
    assert unit["platform"] == "systemd"
    assert unit["kind"] == "registry_module_tick"
    assert unit["module"] == TICK
    assert unit["schedule"]["run_at_load"] is True
    assert unit["schedule"]["start_interval"] > 0
    assert unit["probe_argv"] == ["--probe"]


def test_golden_the_node_contract_names_the_unit_as_its_trigger() -> None:
    contract = yaml.safe_load(
        (REPO_SRC / "omnimarket" / "nodes" / NODE / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert contract["runtime_dispatch"]["host_unit"] == {"unit": UNIT}


def test_golden_the_unit_renders_with_the_module(tmp_path: Path) -> None:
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
        )
    )
    assert result.status == "success", result.stderr
    assert unit["module"] in result.rendered


def test_golden_the_module_answers_its_probe_without_a_write(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-m", TICK, "--probe"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO_SRC)},
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"status": "probe_ok"}
    assert list(tmp_path.iterdir()) == []


def test_golden_a_pass_runs_the_apply_and_writes_the_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    tick = importlib.import_module(TICK)
    calls: list[list[str]] = []

    def apply(argv: list[str]) -> int:
        calls.append(argv)
        return 0

    monkeypatch.setattr(tick, "run_apply", apply)
    assert tick.main(["--state-dir", str(tmp_path)]) == 0
    assert calls == [["--apply"]]
    heartbeat = json.loads((tmp_path / "last-run.json").read_text(encoding="utf-8"))
    assert heartbeat["exit_code"] == 0


def test_error_a_refused_apply_exits_3_and_the_heartbeat_names_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    tick = importlib.import_module(TICK)

    def apply(argv: list[str]) -> int:
        raise RuntimeError("TopicAuthorizationFailedError on a topic")

    monkeypatch.setattr(tick, "run_apply", apply)
    assert tick.main(["--state-dir", str(tmp_path)]) == 3
    heartbeat = json.loads((tmp_path / "last-run.json").read_text(encoding="utf-8"))
    assert heartbeat["exit_code"] == 3
    assert "TopicAuthorizationFailedError" in json.dumps(heartbeat["result"])
