# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26027: a worker spawn whose hook environment lacks its ledger or bus settings is refused, and starts no process."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_worker_spawn_preflight_compute.handlers.handler_worker_spawn_preflight import (
    HandlerWorkerSpawnPreflight,
    WorkerSpawnRefusedError,
    load_required_environment,
    spawn_if_admitted,
)
from omnimarket.nodes.node_worker_spawn_preflight_compute.models.model_worker_spawn_preflight import (
    ModelWorkerSpawnPreflightRequest,
)

pytestmark = pytest.mark.unit

# The variable names come from the declaration the handler reads, so a test never restates them.
_DECLARED = load_required_environment()
_PATH_VAR = _DECLARED["always"][0]
_RULE = _DECLARED["when"][0]
_COMMAND_VAR = _RULE["requires"][0]
GOOD_ENV = {
    _PATH_VAR: "/ledger/L.md",
    _RULE["variable"]: _RULE["equals"],
    _COMMAND_VAR: "python -m omnimarket.work_ledger_bus.cli append --bus-lane dev",
}
REQUIRED = (_PATH_VAR, _COMMAND_VAR)


def _spawn_marker(marker: Path) -> subprocess.Popen[bytes]:
    code = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('started')"
    return subprocess.Popen([sys.executable, "-c", code])


def test_worker_spawn_preflight_declares_the_variables_it_checks() -> None:
    assert _DECLARED["always"] == [_PATH_VAR]
    assert _RULE["requires"] == [_COMMAND_VAR]
    assert _RULE["equals"] == "bus"


def test_worker_spawn_preflight_admits_a_complete_environment(tmp_path: Path) -> None:
    marker = tmp_path / "started"
    child = spawn_if_admitted(GOOD_ENV, lambda: _spawn_marker(marker))
    assert child.wait(timeout=60) == 0
    assert marker.read_text() == "started"


@pytest.mark.parametrize("variable", REQUIRED)
def test_worker_spawn_preflight_refuses_each_variable_unset_in_turn_and_starts_no_process(
    variable: str, tmp_path: Path
) -> None:
    env = {k: v for k, v in GOOD_ENV.items() if k != variable}
    marker = tmp_path / "started"
    with pytest.raises(WorkerSpawnRefusedError) as refused:
        spawn_if_admitted(env, lambda: _spawn_marker(marker))
    assert [r.variable for r in refused.value.result.refusals] == [variable]
    assert variable in str(refused.value)
    assert not marker.exists()


@pytest.mark.parametrize("variable", REQUIRED)
def test_worker_spawn_preflight_refuses_an_empty_value(variable: str) -> None:
    result = HandlerWorkerSpawnPreflight().handle(
        ModelWorkerSpawnPreflightRequest(environment={**GOOD_ENV, variable: "  "})
    )
    assert not result.admitted
    assert result.refusals[0].variable == variable


def test_worker_spawn_preflight_file_mode_host_needs_only_the_ledger_path() -> None:
    env = {_PATH_VAR: GOOD_ENV[_PATH_VAR]}
    assert (
        HandlerWorkerSpawnPreflight()
        .handle(ModelWorkerSpawnPreflightRequest(environment=env))
        .admitted
    )


def test_worker_spawn_preflight_command_line_exits_3_and_names_the_variable() -> None:
    env = {k: v for k, v in GOOD_ENV.items() if k != _PATH_VAR}
    done = subprocess.run(
        [sys.executable, "-m", "omnimarket.nodes.node_worker_spawn_preflight_compute"],
        env={**env, "PYTHONPATH": ":".join(sys.path)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 3
    assert _PATH_VAR in done.stderr


def test_worker_spawn_preflight_control_without_the_gate_the_process_starts(
    tmp_path: Path,
) -> None:
    """The failing control: a spawn with no ledger path variable starts its process when nothing judges it."""
    marker = tmp_path / "started"
    assert _spawn_marker(marker).wait(timeout=60) == 0
    assert marker.read_text() == "started"
