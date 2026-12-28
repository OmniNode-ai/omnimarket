# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The beta board's publish has a declared lab schedule that runs its own command line (OMN-26921).

The board was published only as a step of a macOS launchd tick, so switching that machine's jobs off stopped
both served copies with nothing on the lab to publish them. The node now names a Linux host unit, and the
command line accepts the arguments that unit's tick passes.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.nodes.node_beta_board_effect import runtime_beta_board
from omnimarket.nodes.node_beta_board_effect.models.model_beta_board import (
    ModelBetaBoardRequest,
    ModelBetaBoardResult,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
CONTRACT = ROOT / "src/omnimarket/nodes/node_beta_board_effect/contract.yaml"
UNIT = "beta-board-publish"


def test_the_board_contract_names_a_linux_host_unit_that_runs_it() -> None:
    dispatch = yaml.safe_load(CONTRACT.read_text("utf-8"))["runtime_dispatch"]
    host_unit = ModelRuntimeDispatchTriggers.model_validate(dispatch).host_unit
    assert host_unit is not None, "the board names no host unit of its own"
    assert host_unit.unit == UNIT
    unit = load_units()[UNIT]
    assert unit["platform"] == "systemd"
    assert unit["module"] == "omnimarket.nodes.node_beta_board_effect"
    assert (ROOT / unit["entry_file"]).is_file()


def test_the_schedule_keeps_the_page_fresher_than_the_floor_bound() -> None:
    schedule = load_units()[UNIT]["schedule"]
    assert schedule["run_at_load"] is True
    assert schedule["start_interval"] + schedule["run_timeout_s"] <= 900


def test_the_tick_arguments_build_and_publish_and_leave_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[ModelBetaBoardRequest] = []

    class _Handler:
        def __init__(self, **_: Any) -> None:
            pass

        def handle(self, request: ModelBetaBoardRequest) -> ModelBetaBoardResult:
            seen.append(request)
            return ModelBetaBoardResult(ok=True, stage=request.stage, detail="done")

    monkeypatch.setattr(runtime_beta_board, "HandlerBetaBoard", _Handler)
    monkeypatch.setattr(
        runtime_beta_board,
        "build_cached_source_reader",
        lambda: SimpleNamespace(close=lambda: None),
    )
    state = tmp_path / "state"

    code = runtime_beta_board.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(state)]
    )

    assert code == 0
    assert [(r.stage, r.home) for r in seen] == [("run", str(tmp_path))]
    written = ModelBetaBoardResult.model_validate_json(
        (state / "last-run.json").read_text("utf-8")
    )
    assert written.detail == "done"
