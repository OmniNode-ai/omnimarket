# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The timer entry of the ready limit and the unit that runs it (OMN-27100)."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_landing_ready_limit_effect import runtime_ready_limit_tick
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyLimitResult,
    ModelReadyWrite,
)
from tests.nodes.node_landing_ready_limit_effect.support import REPO

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]


def _write(done: bool) -> ModelReadyWrite:
    return ModelReadyWrite(repository=REPO, number=1, move="draft", done=done)


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({}, 0),
        ({"writes": (_write(True),)}, 0),
        ({"writes": (_write(True), _write(False))}, 1),
        ({"unread": "holds: no answer"}, 3),
    ],
)
def test_the_exit_code_names_how_the_pass_ended(
    fields: dict[str, object], code: int
) -> None:
    result = ModelReadyLimitResult.model_validate({"correlation_id": uuid4(), **fields})
    assert runtime_ready_limit_tick.exit_code(result) == code


def test_a_tick_with_no_settings_writes_its_heartbeat_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("os.environ", {})
    assert runtime_ready_limit_tick.main(["--state-dir", str(tmp_path)]) == 3
    run = json.loads((tmp_path / "last-run.json").read_text(encoding="utf-8"))
    assert run["exit_code"] == 3
    assert run["result"]["acted"] is False
    assert run["result"]["unread"].startswith("settings:")


def test_probe_reads_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert runtime_ready_limit_tick.main(["--probe"]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "probe_ok"}


def test_the_unit_runs_this_module_on_the_host_that_writes_the_state() -> None:
    unit = load_units()["landing-ready-limit-systemd"]
    assert unit["module"] == runtime_ready_limit_tick.__name__
    assert (ROOT / unit["entry_file"]).samefile(runtime_ready_limit_tick.__file__)
    assert "exec_condition_state_writer" in unit
    assert unit["schedule"]["run_timeout_s"] < unit["schedule"]["start_interval"]
