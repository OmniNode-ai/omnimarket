# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An update leaves the files of onex alone while a task runs with them (OMN-26620 AC233).

The real launcher, in an environment that the real uv made. Only the command behind it is a
stand-in, which waits for a model as long as the test wants.

Failure modes, listed before the code:
  K1  a task runs and an update does not see it, so the files go away under the task.
  K2  an update waits for something that is no task: the onex TUI itself, or a page.
  K3  a task begins while an update exchanges the files, and runs with parts of both.
  K4  such a task loses its words, or the text that was fed in.
  K5  a program that the task left behind holds up every update.
  K6  while an update waits for a task, uv can install no other tool either.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnimarket.handlers.tool_environment_swap import (
    no_task,
    only_installation,
    put_in_place,
    task_is_running,
)
from tests.e2e.slow_package_index import PackageIndex
from tests.e2e.test_onex_update_keeps_onex_omn26620_e2e import (
    NEW,
    OLD,
    Machine,
    _publish,
    _until,
)

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(300)]

_HERE = [str(Path(__file__).resolve().parents[2] / "src")]
_HERE += [folder for folder in sys.path if folder.endswith("site-packages")]
_PROGRAM = """
import json
import os
import site
import subprocess
import sys
import time
from pathlib import Path

for folder in {folders!r}:
    site.addsitedir(folder)
sys.path.insert(0, {folders!r}[0])
from omnimarket.nodes.node_onex_sign_in_effect import launcher

HOME = Path(os.environ["HOME"])


def runs(args):
    fed = "" if "-" not in args else sys.stdin.read()
    (HOME / "said").write_text(json.dumps([{version!r}, args, fed]))
    (HOME / "said").rename(HOME / "runs")
    while not (HOME / "answer").exists():
        time.sleep(0.05)
    if "LEAVES" in os.environ:
        subprocess.Popen(["sleep", "30"], start_new_session=True, stdout=2, stderr=2)


def main():
    launcher.hand_over = runs
    (HOME / "begun").touch()
    launcher.main()
"""


def _release(index: PackageIndex, version: str) -> None:
    index.add(
        "omninode-onex",
        version,
        {"onex_program.py": _PROGRAM.format(folders=_HERE, version=version)},
        commands={"onex": "onex_program:main"},
    )


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    """A home with an onex of the Python that runs the tests, whose packages it takes."""
    with PackageIndex(tmp_path / "wheels") as index:
        _release(index, OLD)
        made = Machine(tmp_path, index)
        (made.home / ".onex").mkdir()
        (made.home / ".onex/sign-in-later").touch()
        python = os.path.realpath(sys._base_executable)
        made.uv("tool", "install", "--python", python, f"omninode-onex=={OLD}")
        yield made
        (made.home / "answer").touch()


def _start(
    machine: Machine, *args: str, fed: str = "", **env: str
) -> subprocess.Popen[str]:
    task = subprocess.Popen(
        [str(machine.launchers / "onex"), *args],
        env={**machine.env, **env},
        cwd=machine.home,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert task.stdin
    task.stdin.write(fed)
    task.stdin.close()
    task.stdin = None
    return task


def _running(machine: Machine, task: subprocess.Popen[str]) -> list[object]:
    """What the command was started with, once it runs."""
    place = machine.home / "runs"
    assert _until(lambda: place.exists() or task.poll() is not None)
    assert place.exists(), task.communicate()[0]
    told: list[object] = json.loads(place.read_text())
    return told


def _answered(machine: Machine, task: subprocess.Popen[str]) -> None:
    (machine.home / "answer").touch()
    said, _ = task.communicate(timeout=60)
    assert task.returncode == 0, said


@pytest.mark.parametrize(
    "args",
    [
        ("delegate", "Say hello"),
        ("Say hello",),
        ("Review", "-"),
        ("delegate", "--prompt-file", "-"),
    ],
    ids=["delegate", "in quotes", "with piped text", "from a file"],
)
def test_ac233_an_update_sees_a_task_while_it_runs(
    machine: Machine, args: tuple[str, ...]
) -> None:
    """K1."""
    assert not task_is_running(machine.live)
    task = _start(machine, *args, fed="A text.\n")
    _running(machine, task)
    assert task_is_running(machine.live)
    _answered(machine, task)
    assert not task_is_running(machine.live)


@pytest.mark.parametrize("args", [("tui",), ("models",), ("update",)], ids=" ".join)
def test_ac233_an_update_waits_for_nothing_else(
    machine: Machine, args: tuple[str, ...]
) -> None:
    """K2."""
    command = _start(machine, *args)
    _running(machine, command)
    assert not task_is_running(machine.live)
    _answered(machine, command)


def other_tools_can_be_installed(machine: Machine) -> bool:
    """Whether uv's own lock on its tools is free at some moment of the next seconds."""

    def free() -> bool:
        try:
            with only_installation(machine.live.parent):
                return True
        except BlockingIOError:
            return False

    end = time.monotonic() + 10
    while not free():
        if time.monotonic() > end:
            return False
        time.sleep(0.01)
    return True


def test_ac233_an_update_lets_the_task_end_first(machine: Machine) -> None:
    """K1, K6: onex update itself, with a task that takes longer than everything else."""
    task = _start(machine, "delegate", "Say hello")
    assert _running(machine, task)[0] == OLD
    _publish(machine.index, NEW)
    update = machine.update()
    sent = machine.index.sent
    assert _until(lambda: sent[f"omnimarket-{NEW}-py3-none-any.whl"] > 0)
    time.sleep(5)
    assert update.poll() is None, update.communicate()[0]
    assert _version(machine) == OLD
    assert other_tools_can_be_installed(machine)
    _answered(machine, task)
    said, _ = update.communicate(timeout=60)
    assert update.returncode == 0, said
    assert "Waiting until your running task is done" in said
    assert _version(machine) == NEW


def _version(machine: Machine) -> str:
    [about] = machine.live.glob("lib/python*/site-packages/omninode_onex-*.dist-info")
    return about.name.removeprefix("omninode_onex-").removesuffix(".dist-info")


def test_ac233_a_task_that_begins_during_the_exchange_runs_with_the_new_onex(
    machine: Machine,
) -> None:
    """K3, K4."""
    _release(machine.index, NEW)
    aside = machine.root / "aside"
    before, machine.env = (
        machine.env,
        {
            **machine.env,
            "UV_TOOL_DIR": str(aside / "tools"),
            "UV_TOOL_BIN_DIR": str(aside / "bin"),
        },
    )
    python = os.path.realpath(sys._base_executable)
    machine.uv("tool", "install", "--python", python, f"omninode-onex=={NEW}")
    machine.env = before
    line = ("delegate", "--prompt-file", "-")
    with no_task(machine.live, lambda: None):
        task = _start(machine, *line, fed="the words that were fed in")
        assert _until((machine.home / "begun").exists)
        time.sleep(1)
        assert not (machine.home / "runs").exists(), "it did not wait"
        put_in_place(aside / "tools/omninode-onex", machine.live, machine.launchers)
    assert _running(machine, task) == [NEW, list(line), "the words that were fed in"]
    assert task_is_running(machine.live)
    _answered(machine, task)


def test_ac233_what_a_task_left_behind_holds_up_no_update(machine: Machine) -> None:
    """K5."""
    task = _start(machine, "delegate", "Say hello", LEAVES="1")
    _running(machine, task)
    (machine.home / "answer").touch()
    assert task.wait(60) == 0
    assert not task_is_running(machine.live)
