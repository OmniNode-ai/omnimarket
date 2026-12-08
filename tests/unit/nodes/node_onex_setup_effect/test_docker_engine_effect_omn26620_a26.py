# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 amendment 26, AC171 and AC172: the Docker engine calls live in node_docker_engine_effect.

Failure modes this catches:
1. A Docker engine command is written straight into cli_stack.py again, outside the effect node the
   effect-bypass scanner sanctions (the ratchet then rises; this names the line first).
2. The handler stops sending the command a request names, or a missing program or a hang raises
   instead of answering 127 or 124.
3. The scanner's sanctioned list loses the node, so the node's own calls count as bypasses.
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest

from omnimarket.nodes.node_docker_engine_effect.handlers import handler_docker_engine
from omnimarket.nodes.node_docker_engine_effect.handlers.handler_docker_engine import (
    HandlerDockerEngine,
)
from omnimarket.nodes.node_docker_engine_effect.models.model_docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
)
from omnimarket.nodes.node_onex_setup_effect import cli_stack

_ENGINE_PROGRAMS = {"docker", "docker-compose", "open", "osascript"}


def _commands_named(path: Path) -> list[int]:
    """Lines holding a list or tuple literal whose first item names an engine program."""
    lines = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
            first = node.elts[0]
            if isinstance(first, ast.Constant) and first.value in _ENGINE_PROGRAMS:
                lines.append(node.lineno)
    return lines


def test_the_check_finds_commands_in_the_handler() -> None:
    """Positive control: the same check sees the handler's own commands."""
    assert len(_commands_named(Path(handler_docker_engine.__file__))) >= 6


def test_ac171_cli_stack_names_no_engine_command() -> None:
    assert _commands_named(Path(cli_stack.__file__)) == []


@pytest.mark.parametrize(
    ("operation", "argv"),
    [
        (
            EnumDockerEngineOperation.STATE,
            ["docker", "info", "--format", "{{.ServerVersion}}"],
        ),
        (EnumDockerEngineOperation.COMPOSE_VERSION, ["docker", "compose", "version"]),
        (EnumDockerEngineOperation.DESKTOP_CLI, ["docker", "desktop", "--help"]),
        (EnumDockerEngineOperation.START_DESKTOP, ["docker", "desktop", "start"]),
        (EnumDockerEngineOperation.OPEN_DESKTOP, ["open", "-a", "Docker"]),
        (EnumDockerEngineOperation.STOP_DESKTOP, ["docker", "desktop", "stop"]),
        (
            EnumDockerEngineOperation.QUIT_DESKTOP_APP,
            ["osascript", "-e", 'quit app "Docker"'],
        ),
    ],
)
def test_ac171_each_operation_runs_its_command(
    operation: EnumDockerEngineOperation,
    argv: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[list[str], int]] = []

    def fake(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append((cmd, int(str(kwargs["timeout"]))))
        return subprocess.CompletedProcess(cmd, 3, stdout=" out \n", stderr=" err \n")

    monkeypatch.setattr(handler_docker_engine.subprocess, "run", fake)
    result = HandlerDockerEngine().handle(
        ModelDockerEngineRequest(operation=operation, timeout_s=7)
    )
    assert seen == [(argv, 7)]
    assert (result.code, result.detail, result.output) == (3, "err", "out")


def test_ac171_a_missing_program_is_127_and_a_hang_is_124(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(handler_docker_engine.subprocess, "run", missing)
    request = ModelDockerEngineRequest(operation=EnumDockerEngineOperation.STATE)
    assert HandlerDockerEngine().handle(request).code == 127

    def hangs(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, float(str(kwargs["timeout"])))

    monkeypatch.setattr(handler_docker_engine.subprocess, "run", hangs)
    assert HandlerDockerEngine().handle(request).code == 124


def test_ac172_the_scanner_sanctions_the_node() -> None:
    contract = (
        Path(cli_stack.__file__).parents[1]
        / "node_effect_bypass_scan_effect"
        / "contract.yaml"
    ).read_text(encoding="utf-8")
    line = next(
        x for x in contract.splitlines() if x.strip().startswith("docker_admin: [")
    )
    assert '"**/node_docker_engine_effect/**"' in line, line
