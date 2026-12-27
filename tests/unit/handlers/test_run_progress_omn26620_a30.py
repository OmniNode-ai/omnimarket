# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC196 and AC197: the pipe between a running task and the onex TUI.

The TUI opens a pipe for each task and names it in the environment of the command.

Failure modes:
  H1  a line is lost, or one longer than 64 kB (a long answer) ends the listening.
  H2  a program that the command left behind keeps the pipe open, and the task
      never ends for the TUI.
  H3  each task leaves an open file in the TUI.
  H4  a command that nobody listens to is told of a pipe.
  H5  something that is no progress line breaks the TUI.
  H6  the pipe is handed on to the programs a task starts.
  H7  a listener that reads nothing holds the task up.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import Iterator

import pytest

from omnimarket.handlers import run_progress
from omnimarket.handlers.run_progress import LISTENER, RunProgress
from omnimarket.nodes.node_onex_setup_effect.handlers import handler_onex_command
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)

__all__ = ["pytestmark"]

pytestmark = pytest.mark.unit

LONG = "word " * 60_000

#: Stands for ``onex delegate``: its first word says what it does with the pipe.
_COMMAND = f"""
import json, os, subprocess, sys
name = os.environ.get({LISTENER!r}, "")
print(json.dumps({{"named": bool(name)}}))
if name:
    pipe = os.fdopen(int(name), "w")
    def tell(**said):
        pipe.write(json.dumps(said) + "\\n")
        pipe.flush()
    if sys.argv[1] == "tells":
        tell(step="asking", model="house-model:8b")
        tell(step="writing", model="house-model:8b", text="word " * 60_000, tokens=9, about=True)
    if sys.argv[1] == "nonsense":
        pipe.write("no json\\n[1]\\nnull\\n")
        tell(step="dancing")
        tell(step="asking", colour="red")
        tell(step="checking", model="third-model")
    if sys.argv[1] == "leaves":
        tell(step="asking", model="third-model")
        subprocess.Popen(["sleep", "20"], pass_fds=(int(name),),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
"""


@pytest.fixture(autouse=True)
def command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        handler_onex_command, "onex_argv", lambda: (sys.executable, "-c", _COMMAND)
    )


async def _run(way: str) -> tuple[str, list[RunProgress]]:
    heard: list[RunProgress] = []
    code, out, err = await HandlerOnexCommand().capture_live(
        (way,), print, hear=heard.append
    )
    assert code == 0, err
    return out, heard


async def test_every_line_is_heard_and_a_long_answer_too() -> None:
    """H1."""
    out, heard = await _run("tells")
    assert '"named": true' in out
    assert heard == [
        RunProgress("asking", "house-model:8b"),
        RunProgress("writing", "house-model:8b", LONG, 9, True),
    ]


async def test_a_program_left_behind_does_not_hold_the_task_up() -> None:
    """H2."""
    began = time.monotonic()
    _, heard = await _run("leaves")
    assert time.monotonic() - began < 10
    assert heard == [RunProgress("asking", "third-model")]


async def test_a_task_leaves_no_open_file() -> None:
    """H3."""
    await _run("tells")
    before = len(os.listdir("/dev/fd"))
    for _ in range(4):
        await _run("tells")
    assert len(os.listdir("/dev/fd")) == before


async def test_a_command_without_a_listener_is_told_of_no_pipe() -> None:
    """H4."""
    code, out, _ = await HandlerOnexCommand().capture_live(("tells",), print)
    assert code == 0
    assert '"named": false' in out


async def test_what_is_no_progress_is_passed_over() -> None:
    """H5."""
    _, heard = await _run("nonsense")
    assert heard == [RunProgress("checking", "third-model")]


@pytest.fixture
def pipe(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[int, int]]:
    """Both ends of a pipe that this process tells its steps to."""
    read, write = os.pipe()
    os.set_inheritable(write, True)
    monkeypatch.setenv(LISTENER, str(write))
    run_progress.connect()
    yield read, write
    monkeypatch.delenv(LISTENER, raising=False)
    run_progress.connect()
    os.close(read)
    os.close(write)


def test_the_pipe_is_not_handed_on(pipe: tuple[int, int]) -> None:
    """H6: neither its name nor the pipe itself."""
    assert run_progress.heard()
    assert LISTENER not in os.environ
    assert not os.get_inheritable(pipe[1])


async def test_a_listener_that_reads_nothing_does_not_hold_the_task_up(
    pipe: tuple[int, int],
) -> None:
    """H7: and one that reads again gets whole lines, the newest last."""
    began = time.monotonic()
    for number in range(20):
        run_progress.tell("writing", model="third-model", text=LONG, tokens=number)
    assert time.monotonic() - began < 5

    heard: list[RunProgress | None] = []

    def read_all() -> None:
        with os.fdopen(os.dup(pipe[0]), "rb") as lines:
            for line in lines:
                heard.append(run_progress.from_line(line))
                if heard[-1] is not None and heard[-1].step == "checking":
                    return

    reading = asyncio.create_task(asyncio.to_thread(read_all))
    await asyncio.sleep(0.2)
    await asyncio.to_thread(run_progress.tell, "checking", tokens=21)
    await asyncio.wait_for(reading, 10)
    assert None not in heard
    assert [one.tokens for one in heard if one][-1] == 21


@pytest.mark.parametrize("named", ["", "words", "9999"])
def test_a_name_that_is_no_pipe_is_nobody(
    monkeypatch: pytest.MonkeyPatch, named: str
) -> None:
    """H5, from the other side: the run goes on, and nobody is told."""
    monkeypatch.setenv(LISTENER, named)
    run_progress.connect()
    assert not run_progress.heard()
    run_progress.tell("asking", model="third-model")
