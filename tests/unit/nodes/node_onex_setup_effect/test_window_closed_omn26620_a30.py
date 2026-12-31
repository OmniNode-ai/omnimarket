# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 30 (AC186): closing the terminal window ends onex, on any page.

Seen on a Mac, 2026-12-23: with its window closed, onex went on at 28 to 55% of a
core. Textual draws from a thread of its own, which ends at the first write a closed
window refuses. The queue in front of it then fills and the next drawing waits for
ever. How soon it fills is a race, so here the queue holds one drawing. GNU screen
adds a second cause: its terminals send no signal when they close.

Run as a program, this file opens the onex TUI once for each case, each in a terminal
of its own, closes that terminal as a window is closed, and prints what it saw.

Failure modes:
  C1  onex goes on when its window closes during start-up, on a page or in a task.
  C2  onex ends and a run it started goes on. The stand-in onex never ends by itself
      and keeps writing.
  C3  a read that waits in a thread, as for a local server that does not answer,
      holds the end.
  C4  the window closes and no signal comes, so onex goes on. Here onex is not the
      first program of its terminal, and the one that is keeps the signal to itself.
  C5  the signal comes, then the terminal is seen closed, and the limit starts anew.
  C6  onex is busy, so for that time it sees neither, and it and its runs go on.
  C7  only the limit ends it: what a stopped task leaves behind is then not written.
"""

from __future__ import annotations

import asyncio
import fcntl
import importlib
import json
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

if TYPE_CHECKING:
    from textual.pilot import Pilot

pytestmark = [pytest.mark.unit, pytest.mark.timeout(240)]

#: The most onex may take to end once its window has closed, in seconds.
LIMIT = 10.0

#: What is typed for each case. A page added to the / list is covered too.
CASES = {
    "start-up": "",
    "a task": "hi",
    "a server that does not answer": "/model",
    **{
        f"/{words[0]}": f"/{words[0]}"
        for words in tui_design().customer_commands
        # These open no page.
        if words[0] not in ("update", "login", "logout", "clear", "quit")
    },
    "start-up, no signal": "",
    "a task, no signal": "hi",
    "/model, no signal": "/model",
    "onex is busy": "hi",
}

STAND_IN = """#!{python} -IS
import os, sys, time
with open({folder!r} + "/run-" + str(os.getpid()), "w") as heartbeat:
    while not os.path.exists({stop!r}):
        heartbeat.write("x")
        heartbeat.flush()
        time.sleep(0.05)
"""


def _open(case: str, folder: Path) -> None:
    """The onex TUI on its real terminal; it says in ``folder`` when ``case`` shows."""
    import click

    from omnimarket.nodes.node_onex_setup_effect import cli_tui
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
        HandlerOnexCommand,
    )
    from tests.unit.nodes.node_onex_setup_effect.tui_parts import modules

    async def status() -> cli_tui.ModelTuiStatus:
        return cli_tui.ModelTuiStatus(
            model="a-model", delegation="off", signed_in=True, account="a@b.test"
        )

    async def show(pilot: Pilot[object]) -> None:
        if not CASES[case]:
            return
        await pilot.press(*CASES[case], "enter")
        while (
            len(app.screen_stack) == 1
            and app._active_task is None
            and not app.query_one("#output", cli_tui.OutputPane).blocks
        ):
            await pilot.pause(0.05)
        (folder / "shown").touch()
        if case == "onex is busy":
            time.sleep(60)

    for part in modules():  # each looks it up where it is itself
        if "signed_in_account" in vars(part):
            part.signed_in_account = lambda: "a@b.test"
    cli_tui.who_and_how = lambda _node: ("a@b.test", "")
    runner = HandlerOnexCommand()
    runner._onex = [str(folder / "onex")]
    app = cli_tui.OnexTui(root=click.Group(), runner=runner, load_status=status)
    if case == "a server that does not answer":
        app.recheck_local = lambda: time.sleep(60) or ()
    app.run(auto_pilot=show)


def _written(folder: Path) -> int:
    return sum(run.stat().st_size for run in folder.glob("run-*"))


def _close(case: str, folder: Path, pid: int, window: int) -> tuple[float | None, bool]:
    """Close the window: the seconds onex took to end (None: it went on), and
    whether a run it started went on after it."""
    until = time.monotonic() + 150
    while not _written(folder) or (CASES[case] and not (folder / "shown").exists()):
        assert time.monotonic() < until, f"{case}: nothing to close"
        if select.select([window], [], [], 0.05)[0]:
            os.read(window, 65536)
    os.close(window)
    closed = time.monotonic()
    took: float | None = None
    while took is None and time.monotonic() - closed < LIMIT:
        time.sleep(0.05)
        if os.waitpid(pid, os.WNOHANG)[0]:
            took = round(time.monotonic() - closed, 1)
    if took is None:
        os.killpg(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
    before = _written(folder)
    time.sleep(0.6)
    return took, _written(folder) != before


def _keep_the_signal() -> None:
    """C4: go on as a program that the terminal's first program started."""
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    started = os.fork()
    if started:
        os.waitpid(started, 0)
        os._exit(0)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)


def main(folder: Path) -> None:
    from textual.drivers import _writer_thread

    # Loaded once here, and only opened in each terminal.
    importlib.import_module("omnimarket.nodes.node_onex_setup_effect.cli_tui")

    assert _writer_thread.MAX_QUEUED_WRITES  # Textual still draws through a queue
    _writer_thread.MAX_QUEUED_WRITES = 1
    windows: dict[str, tuple[int, int]] = {}
    for case in CASES:
        pid, window = pty.fork()
        if pid == 0:
            for _, other in windows.values():
                os.close(other)  # a terminal closes with its last holder
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
            if case.endswith("no signal"):
                _keep_the_signal()
            _open(case, folder / case.strip("/"))
            sys.exit(0)
        windows[case] = pid, window
    with ThreadPoolExecutor(len(windows)) as pool:
        saw = pool.map(
            lambda case: _close(case, folder / case.strip("/"), *windows[case]), windows
        )
        print(json.dumps(dict(zip(windows, saw, strict=True))))


def test_ac186_closing_the_window_ends_onex_and_the_runs_it_started(
    tmp_path: Path,
) -> None:
    stop = tmp_path / "stop"
    for case in CASES:
        folder = tmp_path / case.strip("/")
        folder.mkdir()
        (folder / "onex").write_text(
            STAND_IN.format(python=sys.executable, folder=str(folder), stop=str(stop))
        )
        (folder / "onex").chmod(0o755)
    home = {"HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path / "cache")}
    try:
        done = subprocess.run(
            [sys.executable, __file__, str(tmp_path)],
            env={
                **os.environ,
                **home,
                "TERM": "xterm-256color",
                "PYTHONPATH": os.pathsep.join(sys.path),
            },
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        stop.touch()
    assert done.returncode == 0, done.stderr
    saw = json.loads(done.stdout)
    assert saw.keys() == CASES.keys()
    went_on = [case for case, (took, _) in saw.items() if took is None]
    left = [case for case, (_, left) in saw.items() if left]
    assert (went_on, left) == ([], []), saw  # C1, C3, C4 and C6; C2


async def test_ac186_told_from_the_watching_thread_the_tui_ends_by_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C7: Textual closes a screen only in the context the TUI runs in."""
    import click
    from textual.drivers.headless_driver import HeadlessDriver

    from omnimarket.nodes.node_onex_setup_effect import cli_tui, tui_terminal

    told: list[Callable[[], None]] = []
    limits: list[float] = []
    monkeypatch.setattr(
        HeadlessDriver, "watch_window", lambda _, closed: told.append(closed), False
    )
    monkeypatch.setattr(tui_terminal, "end_after", limits.append)
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: "a@b.test")

    async def status() -> cli_tui.ModelTuiStatus:
        return cli_tui.ModelTuiStatus(delegation="off", signed_in=True)

    app = cli_tui.OnexTui(root=click.Group(), load_status=status)
    async with app.run_test() as pilot:
        await pilot.pause()
        thread = threading.Thread(target=told[0])
        thread.start()
        for _ in range(100):
            await asyncio.sleep(0.05)
            if app.return_code is not None:
                break
        thread.join()
    assert app.return_code == 0
    assert limits  # and the limit is set, should that not work


TWICE = """
import time
from omnimarket.nodes.node_onex_setup_effect.tui_terminal import end_after

end_after(2)
print("started", flush=True)
for _ in range(60):
    time.sleep(0.5)
    end_after(2)
"""


def test_ac186_a_second_sign_of_the_closed_window_does_not_start_the_limit_anew() -> (
    None
):
    """C5: two seconds from the first sign, however many follow."""
    with subprocess.Popen(
        [sys.executable, "-c", TWICE], stdout=subprocess.PIPE, text=True
    ) as onex:
        assert onex.stdout is not None
        assert onex.stdout.readline() == "started\n"
        began = time.monotonic()
        try:
            assert onex.wait(timeout=20) == -signal.SIGALRM
        finally:
            onex.kill()
    assert time.monotonic() - began < 6


if __name__ == "__main__":
    main(Path(sys.argv[1]))
