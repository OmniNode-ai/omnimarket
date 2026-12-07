# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An empty listing says what it found (OMN-26620 AC57)."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_model_setup_effect.cli_connections import (
    connections_command,
)
from omnimarket.nodes.node_onex_setup_effect import cli_stack

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def empty_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))


def _compose(monkeypatch: pytest.MonkeyPatch, code: int, err: str, out: str) -> None:
    async def run(_argv: list[str]) -> tuple[int, str, str]:
        return code, err, out

    monkeypatch.setattr(cli_stack, "run_compose", run)


def test_empty_listings_say_so(monkeypatch: pytest.MonkeyPatch) -> None:
    connections = CliRunner().invoke(connections_command, [])
    assert connections.exit_code == 0, connections.output
    assert "No named model connections yet." in connections.output
    assert "onex models list" in connections.output

    _compose(monkeypatch, 0, "", "")
    stack = CliRunner().invoke(cli_stack.stack_group, ["status"])
    assert stack.exit_code == 0, stack.output
    assert "The self-hosted stack has no services yet." in stack.output


@pytest.mark.parametrize(
    ("code", "error", "words"),
    [
        (127, "docker: command not found", "Docker is not running or not installed."),
        (1, "permission denied while connecting", "Docker refused access."),
        (1, "something else", "The stack could not be read."),
    ],
)
def test_a_stack_that_cannot_be_read_says_why(
    monkeypatch: pytest.MonkeyPatch, code: int, error: str, words: str
) -> None:
    _compose(monkeypatch, code, error, "")
    result = CliRunner().invoke(cli_stack.stack_group, ["status"])
    assert words in result.output, result.output
    assert "no services" not in result.output


def test_json_stays_machine_readable(monkeypatch: pytest.MonkeyPatch) -> None:
    _compose(monkeypatch, 0, "", "")
    assert (
        CliRunner().invoke(cli_stack.stack_group, ["status", "--json"]).output.strip()
        == '{"stack": []}'
    )
    listed = CliRunner().invoke(connections_command, ["--json"])
    assert listed.output.startswith("{"), listed.output
