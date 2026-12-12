"""The main session never runs an inline program or a recursive transcript scan (OMN-20893).

2026-12-03 about 14:10Z the orchestrator main session ran inline python heredocs that scanned every
session transcript (tens of MB) and a recursive grep over the projects folder, each with the default
timeout; the wait guard admitted them because it judged only a declared timeout above two minutes
and a few shapes, and the operator had to interrupt. The commands are recorded in
``fixtures/foreground_heavy_commands.json``. Each refused one is refused in an operator-facing main
session in both access modes and names the background Workflow; a Workflow agent (``agent_id``)
passes; the admitted list (single-file reads, gh, short scripts by path) keeps passing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_operator_access_mode_effect.handlers.handler_foreground_bash_guard import (
    HandlerForegroundBashGuard,
)
from omnimarket.nodes.node_operator_access_mode_effect.models.model_foreground_bash_request import (
    ModelForegroundBashRequest,
)

from .test_foreground_wait_guard import FACING, SESSIONS, _bash

CASES: dict[str, list[dict[str, Any]]] = json.loads(
    (
        Path(__file__).resolve().parent / "fixtures" / "foreground_heavy_commands.json"
    ).read_text(encoding="utf-8")
)
REFUSED = [pytest.param(c["command"], id=c["id"]) for c in CASES["refused"]]
ADMITTED = [pytest.param(c["command"], id=c["id"]) for c in CASES["admitted"]]


def _handle(command: str, *, main: bool = True, facing: bool = True, mode: str = ""):
    return HandlerForegroundBashGuard().handle(
        ModelForegroundBashRequest(
            command=command,
            main_session=main,
            operator_facing=facing,
            permission_mode=mode,
        )
    )


@pytest.mark.parametrize("command", REFUSED)
def test_a_heavy_call_refuses_both_modes_and_names_the_workflow(
    command: str, tmp_path: Path
) -> None:
    for name in FACING:
        code, said = _bash(name, tmp_path, command)
        assert code == 2, (name, said)
        assert "background Workflow" in said, said
        assert "OMN-20893" in said, said


@pytest.mark.parametrize("command", REFUSED)
def test_a_heavy_call_is_background_allowed_inside_a_workflow_agent(
    command: str, tmp_path: Path
) -> None:
    for name in SESSIONS:
        code, said = _bash(name, tmp_path, command, agent_id="wf-agent-1")
        assert code == 0, (name, said)
        assert said == ""


@pytest.mark.parametrize("command", REFUSED)
def test_the_heavy_refusal_is_mode_independent(command: str, tmp_path: Path) -> None:
    said = {name: _bash(name, tmp_path, command)[1] for name in FACING}
    assert said["local_cli"] == said["remote_bridge"]


@pytest.mark.parametrize("command", ADMITTED)
def test_a_light_call_stays_admitted(command: str, tmp_path: Path) -> None:
    for name in FACING:
        code, said = _bash(name, tmp_path, command)
        assert code == 0, (name, command, said)


@pytest.mark.parametrize("command", REFUSED)
def test_a_headless_session_is_held_to_the_shape_rules_only(command: str) -> None:
    assert _handle(command, facing=False, mode="bypassPermissions").allowed


def test_the_refusal_is_not_the_old_wait_text() -> None:
    verdict = _handle("grep -rn x ~/.claude/projects", mode="bypassPermissions")
    assert not verdict.allowed
    assert "heavy" in verdict.reason
