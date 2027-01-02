# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hourly tick starts a model only for a comment without the actor line (OMN-28386).

The real command, handler and comment reader run; the ticketing node's answer, the ledger
read and the model start are stood in for.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_hourly_tick_effect import runtime_hourly_tick_cli as cli
from omnimarket.nodes.node_hourly_tick_effect.handlers import (
    comment_precheck,
    handler_hourly_tick,
)

ACTOR = "actor: sweep (sonnet)"
CHECKPOINTS = ".claude_scratch/checkpoints/2026-09-04-usage-window-checkpoint.md"
POINTER = ".claude_scratch/checkpoints/linear-sweep-last.txt"
# Recent stamps: the command reads the clock, and the ledger window has a limit.
NOW = datetime.now(UTC) - timedelta(hours=1)
SINCE = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture(autouse=True)
def _times_of_this_test() -> None:
    """Take the time when the test runs: one taken at load ages past the limit."""
    global NOW, SINCE
    NOW = datetime.now(UTC) - timedelta(hours=1)
    SINCE = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")


class _Tick:
    def __init__(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = home
        self.starts: list[list[str]] = []
        self.asked: list[list[str]] = []
        self.answer = subprocess.CompletedProcess([], 0, "", "")
        (home / CHECKPOINTS).parent.mkdir(parents=True)
        (home / CHECKPOINTS).write_text(f"- {SINCE} 60m checkpoint: earlier\n")
        (home / POINTER).write_text(SINCE + "\n")
        monkeypatch.setenv("OMNI_HOME", str(home))
        monkeypatch.setattr(
            handler_hourly_tick,
            "read_new_comments",
            comment_precheck.read_new_comments,
        )
        monkeypatch.setattr(
            handler_hourly_tick,
            "read_ledger_rows_via_node",
            lambda _reader, _hours: (f"{SINCE} | CLAIM | lane=x | y",),
        )
        monkeypatch.setattr(comment_precheck.subprocess, "run", self._run)
        monkeypatch.setattr(
            cli.os, "execvp", lambda _file, argv: self.starts.append(list(argv))
        )

    def _run(self, command: list[str], **kwargs: Any) -> Any:
        self.asked.append(command)
        return self.answer

    def listed(self, *first_lines: str, complete: bool = True) -> None:
        result = {
            "comments": [{"first_line": line} for line in first_lines],
            "comments_complete": complete,
        }
        self.answer = subprocess.CompletedProcess(
            [], 0, json.dumps({"payload": {"result": result}}) + "\n", ""
        )

    def fire(self) -> int:
        return cli.main(
            ["--state-store", "files", "--fire-id", "fire-123", "--then", "model", "-p"]
        )


@pytest.fixture
def tick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Tick:
    return _Tick(tmp_path, monkeypatch)


@pytest.mark.parametrize("first_lines", [(), (ACTOR, "Actor: q-lane (model-x)")])
def test_no_model_starts_without_a_comment_to_act_on(
    tick: _Tick, first_lines: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    tick.listed(*first_lines)
    assert tick.fire() == 0
    assert tick.starts == []
    assert "no model started" in capsys.readouterr().out
    assert tick.asked[0][3:6] == ["list-comments", "--since", SINCE]
    assert (tick.home / POINTER).read_text() != SINCE + "\n"
    result = tick.home / ".onex_state/morning-workflows/results/fire-123.json"
    assert json.loads(result.read_text())["phase"] == "completed"


@pytest.mark.parametrize(
    ("first_lines", "complete"),
    [
        ((ACTOR, "can this land?"), True),
        (("actor: me, not a lane",), True),
        ((ACTOR,), False),
    ],
)
def test_a_comment_without_the_actor_line_starts_the_model_once(
    tick: _Tick, first_lines: tuple[str, ...], complete: bool
) -> None:
    tick.listed(*first_lines, complete=complete)
    tick.fire()
    assert tick.starts == [["model", "-p"]]
    assert (tick.home / POINTER).read_text() == SINCE + "\n"
    fires = tick.home / ".onex_state/hourly-tick/fires/fire-123.prepared.json"
    assert fires.is_file()


def test_a_failed_comment_read_starts_no_model_and_keeps_the_pointer(
    tick: _Tick,
) -> None:
    tick.answer = subprocess.CompletedProcess([], 69, "", "bus unavailable")
    with pytest.raises(RuntimeError):
        tick.fire()
    assert tick.starts == []
    assert (tick.home / POINTER).read_text() == SINCE + "\n"


def test_the_comment_read_hands_the_ticket_command_the_workspace_root(
    tick: _Tick,
) -> None:
    """The ticket command refuses its bus without it, and the driver exports no default."""
    tick.listed()
    tick.fire()
    asked = tick.asked[0]
    assert asked[asked.index("--omnibase-path") + 1] == str(tick.home)
