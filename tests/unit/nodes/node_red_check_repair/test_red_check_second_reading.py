# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared command, the runtime ownership and the deciding lines (OMN-28946)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from uuid import UUID

import pytest
import yaml
from omnibase_core.runtime.runtime_local import RuntimeLocal
from pydantic import ValidationError

from omnimarket.models.red_check_repair.model_red_check_observation import (
    ModelRedCheckObservation as Seen,
)
from omnimarket.models.red_check_repair.model_red_check_repair_request import (
    ModelRedCheckRepairRequest,
)
from omnimarket.nodes import node_red_check_repair_orchestrator
from omnimarket.nodes.node_red_check_repair_orchestrator.container.container_red_check_repair import (
    RED_CHECK_STEPS,
)
from omnimarket.nodes.node_red_check_repair_step_effect import (
    HandlerRedCheckRepairStep,
)
from tests.unit.nodes.node_red_check_repair.test_red_check_host_steps import (
    Commands,
    run,
)
from tests.unit.nodes.node_red_check_repair.test_red_check_repair import (
    RUN,
    _fold,
    _two_red_lab_tries,
)

CONTRACT = Path(node_red_check_repair_orchestrator.__file__).parent / "contract.yaml"


def test_the_container_binds_the_step_protocol_to_the_host_step_handler() -> None:
    assert isinstance(RED_CHECK_STEPS, HandlerRedCheckRepairStep)


def test_the_orchestrator_contract_declares_what_it_depends_on() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert {d["name"] for d in contract["dependencies"]} == {
        "omnimarket.nodes.node_red_check_repair_reducer",
        "omnimarket.nodes.node_red_check_repair_step_effect",
    }


def test_the_declared_command_path_runs_with_no_test_double(tmp_path: Path) -> None:
    """The runtime builds the handler itself, as the declared ``onex node`` does."""
    request = RUN.model_copy(
        update={
            "run_id": UUID("33333333-3333-3333-3333-333333333333"),
            "worktree": str(tmp_path),
            "test_argv": (sys.executable, "-c", "raise SystemExit(0)"),
            "state_root": str(tmp_path / "state"),
        }
    )
    path = tmp_path / "request.json"
    path.write_text(request.model_dump_json(), encoding="utf-8")
    RuntimeLocal(
        workflow_path=CONTRACT, state_root=tmp_path / "runtime", input_path=path
    ).run()
    outcome = tmp_path / "state" / f"{request.run_id}.outcome.json"
    assert json.loads(outcome.read_text(encoding="utf-8"))["outcome"] == "not_red"


def test_equal_lab_and_sonnet_routes_are_refused() -> None:
    fields = RUN.model_dump() | {"sonnet_backend_id": RUN.lab_backend_id}
    with pytest.raises(ValidationError, match="must differ"):
        ModelRedCheckRepairRequest.model_validate(fields)


def test_a_last_try_that_edits_nothing_ends_the_run() -> None:
    state = _fold(
        *_two_red_lab_tries(), Seen(kind="edit_failed", backend_id="sonnet-rung")
    )
    assert (state.state, state.outcome) == ("recording", "tries_exhausted")


@pytest.mark.parametrize(
    "verdict", ["REFUSE: I cannot ACCEPT this", "NOT ACCEPTED", "ACCEPTED? No"]
)
def test_a_refusal_that_contains_the_word_accept_is_a_refusal(
    tmp_path: Path, verdict: str
) -> None:
    assert run(tmp_path, Commands(verdict=verdict)).outcome == "reading_refused"


def test_only_the_edited_paths_are_staged(tmp_path: Path) -> None:
    commands = Commands()
    run(tmp_path, commands)
    added = [c for c in commands.calls if c[:2] == ("git", "add")]
    assert added == [("git", "add", "--", "src/pkg/x.py")]


def test_an_edit_that_changed_no_file_is_a_failed_try(tmp_path: Path) -> None:
    commands = Commands(green_after=9, changed=())
    state = run(tmp_path, commands)
    assert state.outcome == "tries_exhausted"
    assert state.tries == 3
    assert sum(c[0] == "pytest" for c in commands.calls) == 1
    assert not any(c[:2] == ("git", "add") for c in commands.calls)
