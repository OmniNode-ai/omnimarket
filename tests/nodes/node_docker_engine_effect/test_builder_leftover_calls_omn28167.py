# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The engine calls that remove a leftover image builder belong to node_docker_engine_effect (OMN-28167)."""

from __future__ import annotations

import subprocess

import pytest

from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
)
from omnimarket.nodes.node_docker_engine_effect.handlers import handler_docker_engine
from omnimarket.nodes.node_docker_engine_effect.handlers.handler_docker_engine import (
    HandlerDockerEngine,
    command_for,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("name", "argv"),
    [
        ("BUILDER_CACHE_SIZE", ("docker", "exec", "node0", "buildctl", "du")),
        ("REMOVE_CONTAINER", ("docker", "rm", "-f", "node0")),
    ],
)
def test_each_leftover_call_has_its_command(name: str, argv: tuple[str, ...]) -> None:
    request = ModelDockerEngineRequest(
        operation=EnumDockerEngineOperation[name], reference="node0"
    )
    assert command_for(request) == argv


def test_the_node_has_no_call_that_removes_a_volume() -> None:
    assert "REMOVE_VOLUME" not in EnumDockerEngineOperation.__members__


def test_builder_facts_reads_the_volume_at_the_given_state_directory() -> None:
    request = ModelDockerEngineRequest(
        operation=EnumDockerEngineOperation["BUILDER_FACTS"],
        reference="node0",
        state_dir="/var/lib/buildkit",
    )
    argv = command_for(request)
    assert argv[:3] == ("docker", "inspect", "--format")
    assert 'eq .Destination "/var/lib/buildkit"' in argv[3]
    assert argv[4] == "node0"


@pytest.mark.parametrize("reference", [None, "", "--force"])
def test_a_missing_or_option_like_target_is_refused(reference: str | None) -> None:
    request = ModelDockerEngineRequest(
        operation=EnumDockerEngineOperation["REMOVE_CONTAINER"], reference=reference
    )
    with pytest.raises(ValueError, match="reference"):
        command_for(request)


def test_the_handler_says_what_it_ran(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="Total:\t1GB\n", stderr="")

    monkeypatch.setattr(handler_docker_engine.subprocess, "run", run)
    result = HandlerDockerEngine().handle(
        ModelDockerEngineRequest(
            operation=EnumDockerEngineOperation["BUILDER_CACHE_SIZE"],
            reference="node0",
        )
    )
    assert result.argv == ("docker", "exec", "node0", "buildctl", "du")
    assert (result.code, result.output) == (0, "Total:\t1GB")
