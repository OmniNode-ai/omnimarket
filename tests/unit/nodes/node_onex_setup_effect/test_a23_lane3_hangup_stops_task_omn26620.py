# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 9 (AC121): closing the terminal stops the task.

Seen: closing the terminal window mid-task left ``onex delegate`` running, still
calling the model, because each onex run starts in its own session and nothing
caught the hangup. The test runs the onex TUI in a child process with a
stand-in ``onex`` whose task is a grandchild that writes a heartbeat. It sends
the hangup (or terminate) and then watches the heartbeat.

Failure modes:
  H9a  the TUI dies on the signal but the task's process group goes on (heartbeat
       keeps ticking).
  H9b  only the stand-in's own process is stopped, not its child (a grandchild
       keeps ticking).
  H9c  the TUI does not exit after the signal.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import textwrap
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

STAND_IN = textwrap.dedent(
    '''\
    #!{python}
    """A stand-in onex: any command but `delegate` ends at once; `delegate` runs a
    child that writes a heartbeat every 50 ms, as a model call would keep going."""
    import os, sys, time
    folder = {folder!r}
    if sys.argv[1:2] != ["delegate"]:
        sys.exit(0)
    if os.fork() == 0:  # the grandchild of the TUI
        with open(os.path.join(folder, "pid"), "w") as f:
            f.write(str(os.getpid()))
        while True:
            with open(os.path.join(folder, "heartbeat"), "a") as f:
                f.write("x")
            time.sleep(0.05)
    time.sleep(600)
    '''
)

DRIVER = textwrap.dedent(
    """\
    import asyncio, sys
    from pathlib import Path
    folder = Path({folder!r})
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import HandlerOnexCommand
    from textual.command import CommandPalette

    import click
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    # Every onex command needs a sign-in (OMN-25070 amendment 8): the child has an
    # empty HOME, so say who is signed in, or the sign-in screen eats the keys.
    cli_tui.signed_in_account = lambda: "a@b.test"
    cli_tui.who_and_how = lambda _node: ("a@b.test", "")

    # With the omninode-onex launcher installed (CI, OMN-19998) the install asks for a
    # sign-in; this child never reads the machine's own, so a person is signed in.
    from omnimarket.nodes.node_onex_setup_effect import cli_tui
    cli_tui.signed_in_account = lambda: "a@b.test"
    cli_tui.who_and_how = lambda _node: ("a@b.test", "")

    @click.group()
    def _root(): pass

    async def status():
        return ModelTuiStatus(model="Qwen3.8-27B", delegation="off", signed_in=True, account="a@b.test")

    async def main():
        runner = HandlerOnexCommand()
        runner._onex = [str(folder / "onex")]
        app = OnexTui(root=_root, runner=runner, load_status=status)
        async with app.run_test(size=(120, 34)) as pilot:
            for _ in range(6):
                await pilot.pause()
            for key in "hi":
                await pilot.press(key)
            await pilot.press("enter")
            for _ in range(200):
                if (folder / "heartbeat").exists():
                    break
                await asyncio.sleep(0.05)
            (folder / "ready").write_text("1")
            # Wait for the signal: the app exits by itself when it is caught.
            for _ in range(300):
                if not app.is_running:
                    break
                await asyncio.sleep(0.1)
        (folder / "exited").write_text("1")

    asyncio.run(main())
    """
)


def _ticks(folder: Path) -> int:
    path = folder / "heartbeat"
    return len(path.read_text()) if path.exists() else 0


@pytest.fixture
def run(tmp_path: Path) -> Iterator[Callable[[], subprocess.Popen[bytes]]]:
    stand_in = tmp_path / "onex"
    stand_in.write_text(STAND_IN.format(python=sys.executable, folder=str(tmp_path)))
    stand_in.chmod(0o755)
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER.format(folder=str(tmp_path)))
    home = tmp_path / "home"
    home.mkdir()
    started: list[subprocess.Popen[bytes]] = []

    def go() -> subprocess.Popen[bytes]:
        env = {**os.environ, "HOME": str(home), "XDG_CACHE_HOME": str(home / "c")}
        process = subprocess.Popen(
            [sys.executable, str(driver)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        started.append(process)
        assert process.stdout is not None
        deadline = time.monotonic() + 60
        while not (tmp_path / "ready").exists():
            assert process.poll() is None, process.stdout.read().decode()
            assert time.monotonic() < deadline, "the TUI never started the task"
            time.sleep(0.05)
        return process

    yield go
    for process in started:
        process.kill()
    pid = tmp_path / "pid"
    if pid.exists():
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(pid.read_text()), signal.SIGKILL)


@pytest.mark.parametrize("sent", [signal.SIGHUP, signal.SIGTERM])
def test_a_hangup_or_terminate_stops_the_running_task(
    run: Callable[[], subprocess.Popen[bytes]],
    tmp_path: Path,
    sent: signal.Signals,
) -> None:
    process = run()
    # The task is running: its heartbeat is ticking.
    before = _ticks(tmp_path)
    ran_by = time.monotonic() + 15
    while _ticks(tmp_path) <= before and time.monotonic() < ran_by:
        time.sleep(0.1)
    assert _ticks(tmp_path) > before, "the stand-in task never ran"
    process.send_signal(sent)
    try:
        process.wait(timeout=20)
    except subprocess.TimeoutExpired:  # H9c
        pytest.fail("the TUI did not exit after the signal")
    time.sleep(0.3)  # anything still running writes in this time
    settled = _ticks(tmp_path)
    time.sleep(0.6)
    assert _ticks(tmp_path) == settled, (
        "the task kept running after the TUI went"
    )  # H9a, H9b
