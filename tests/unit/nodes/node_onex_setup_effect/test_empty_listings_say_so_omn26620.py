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
    # The engine answers unless the error is one only an unreachable Docker gives
    # (OMN-27473 AC1: a daemon that answers is never "unreadable").
    problem = cli_stack.engine_problem(code, err)
    monkeypatch.setattr(
        cli_stack,
        "_engine_answer",
        lambda **_: (problem, err) if problem else (None, ""),
    )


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
        (
            127,
            "docker: command not found",
            "Docker isn't running or isn't installed, so start Docker or get it at docker.com and try again.",
        ),
        (1, "permission denied while connecting", "Docker refused access."),
        (1, "something else", "The self-hosted stack has no services yet."),
    ],
)
def test_a_stack_that_cannot_be_read_says_why(
    monkeypatch: pytest.MonkeyPatch, code: int, error: str, words: str
) -> None:
    _compose(monkeypatch, code, error, "")
    result = CliRunner().invoke(cli_stack.stack_group, ["status"])
    assert words in result.output, result.output
    if "no services" not in words:
        assert "no services" not in result.output


def test_json_stays_machine_readable(monkeypatch: pytest.MonkeyPatch) -> None:
    _compose(monkeypatch, 0, "", "")
    assert (
        CliRunner().invoke(cli_stack.stack_group, ["status", "--json"]).output.strip()
        == '{"stack": []}'
    )
    listed = CliRunner().invoke(connections_command, ["--json"])
    assert listed.output.startswith("{"), listed.output


@pytest.mark.parametrize(
    ("code", "error", "word"),
    [
        (0, "", "stack_status_no_services"),
        (127, "docker: command not found", "stack_status_unavailable"),
        (1, "permission denied while connecting", "stack_status_permission"),
    ],
)
def test_the_status_sentences_come_from_tui_design(
    monkeypatch: pytest.MonkeyPatch, code: int, error: str, word: str
) -> None:
    """Review w3-rev2 note 2: these four status sentences were English written in
    cli_stack.py. Each is now a word in tui_design.yaml, so planting a new word
    there changes what onex stack status says."""
    real = cli_stack.tui_design()
    planted = f"Planted {word} sentence."
    design = real.model_copy(update={"words": {**real.words, word: planted}})
    monkeypatch.setattr(cli_stack, "tui_design", lambda: design)
    _compose(monkeypatch, code, error, "")
    result = CliRunner().invoke(cli_stack.stack_group, ["status"])
    assert planted in result.output, result.output
