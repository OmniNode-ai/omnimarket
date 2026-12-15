# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex stack status` names the fix when it cannot read the stack (OMN-26620 AC164).

Failure modes, from a 2026-12-15 review of the stack commands:
  status_without_fix      with Docker stopped or missing, status says what is wrong and no next step (AC164)
  status_shows_docker     a failed status prints Docker's own text, a path or an error code (AC164)
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_docker_engine_effect.handlers import (
    handler_docker_engine as docker_engine,
)
from omnimarket.nodes.node_onex_setup_effect import cli_stack
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

pytestmark = pytest.mark.unit

#: Docker's own text for a failed command: a path, an error code and a daemon word.
DOCKER_TEXT = (
    "Error response from daemon: driver failed programming external connectivity "
    "on endpoint onex-self-hosted-postgres-1 (/var/run/docker.sock): errno 98 EADDRINUSE"
)
LEAKS = ("/var/run/docker.sock", "errno", "EADDRINUSE", "Error response from daemon")
#: Each failure sentence names its next step with one of these (AC164 "with the fix").
NEXT_STEPS = (
    "try again",
    "run onex",
    "run docker",
    "quit it from",
    "check your",
    "check that",
    "check the",
)


@pytest.fixture
def compose_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Every compose call fails with Docker's own text."""

    async def run(cmd: list[str]) -> tuple[int, str, str]:
        return 1, DOCKER_TEXT, ""

    monkeypatch.setattr(cli_stack, "run_compose", run)
    monkeypatch.setenv("HOME", str(tmp_path))


@pytest.mark.parametrize(
    ("engine_error", "key"),
    [
        (
            "Cannot connect to the Docker daemon at " + DOCKER_TEXT,
            "stack_status_unavailable",
        ),
        (
            "permission denied while trying to connect to " + DOCKER_TEXT,
            "stack_status_permission",
        ),
    ],
)
def test_ac164_status_failure_line_names_its_next_step(
    compose_fails: None,
    monkeypatch: pytest.MonkeyPatch,
    engine_error: str,
    key: str,
) -> None:
    monkeypatch.setattr(docker_engine, "_run", lambda *_, **__: (1, engine_error, ""))
    result = CliRunner().invoke(cli_stack.stack_group, ["status"])
    assert not any(leak in result.output for leak in LEAKS), result.output
    sentence = tui_design().words[key]
    assert [line for line in result.output.splitlines() if line.strip()] == [sentence]
    assert any(step in sentence.lower() for step in NEXT_STEPS), sentence


def test_ac164_the_unreadable_status_sentence_names_its_next_step() -> None:
    """The third status sentence: no branch reaches it from a failed compose
    (a Docker that answers is never unreadable, OMN-27473), so its words are checked."""
    sentence = tui_design().words["stack_status_unreadable"]
    assert any(step in sentence.lower() for step in NEXT_STEPS), sentence
