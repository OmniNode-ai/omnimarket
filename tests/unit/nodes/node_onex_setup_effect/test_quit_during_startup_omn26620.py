# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC39: quitting during start-up prints no traceback and leaves no
onex child process.

Seen: the TUI starts five onex reads as it opens (``models list`` and ``models
connections`` for the setup and again for the status bar, and ``dashboard
status``). A quit while they ran printed ``Exception ignored in
BaseSubprocessTransport.__del__ ... RuntimeError: Event loop is closed``, with
``subprocess N is still running`` and unclosed pipe transports: a cancelled run
was killed but never waited for, so its transport was collected after the loop
had closed.

The tests run a child Python (its own HOME, no network) with a stand-in
``onex`` that records its pid and holds its pipes open until the test writes a
stop file, as a slow real one does. Nothing is ever signalled by pid number:
every stand-in ends itself when the test is done.

Failure modes:
  Q1  an onex run started at start-up is still running (or unreaped) after quit.
  Q2  the quit writes a traceback, ``Event loop is closed``, an unclosed
      transport or a still-running subprocess warning to stderr.
  Q3  the app leaves its start-up reads to whoever closes the loop: a loop
      closed without cancelling them keeps their onex runs going.
  Q4  one read's cleanup is slower than another's: the quit goes on as soon as
      the first is reaped (gather stops waiting) and the other is cut short.
  Q5  a read cut off by a timeout leaves its child or its transport behind
      (capture, stream and capture_live; stream while it writes stdin too).
  Q6  a run that closed its pipes early but still runs is not stopped when cut
      off (the wait after the read was outside the cancel handling).
  Q7  the cut-off read does not raise: cancellation is swallowed.
  Q8  stop_running (hangup, quit) does not see a capture_live run.
  Q9  a pipe held by a process outside the run's session makes the cancel wait
      for ever instead of a bounded time.
  Q10 the quit comes while a read's launch is still inside
      create_subprocess_exec (no run handed back yet), and the loop is closed.

Open, not covered here: a run whose first process has exited while a child it
left in the run's group still holds the pipe. Once that first process is gone
its pid alone no longer proves the group is this run's, so the child is not
signalled; the cut-off read still returns within the bound and closes its
transport.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import psutil
import pytest

pytestmark = [pytest.mark.unit, pytest.mark.timeout(240)]

QUITS = 20
#: How long a cut-off read runs before its timeout fires.
CUT = 1.0
#: The most a quit, or the cleanup of a cut-off read, may take.
BOUND = 5.0
#: The five reads the TUI starts as it opens.
STARTUP_READS = [
    "dashboard status --json",
    "models connections --json",
    "models connections --json",
    "models list --json",
    "models list --json",
]

STAND_IN = textwrap.dedent(
    '''\
    #!{python}
    """A stand-in onex. It records its pid and argv, says one line, and holds its
    pipes open until the test writes its stop file (at most 60 s). How it holds
    is set per command in modes.json:
      hold    the default
      escape  a helper in its own session also holds stdout; the stand-in
              records itself only once the helper has recorded itself
      eof     closes stdout and stderr, then keeps running
    """
    import json, os, sys, time
    folder = {folder!r}
    argv = " ".join(sys.argv[1:])
    with open(os.path.join(folder, "modes.json")) as f:
        mode = json.load(f).get(argv, "hold")


    def note(kind):
        # Written whole, then moved in: a reader never sees a half-written note.
        name = str(os.getpid())
        draft = os.path.join(folder, "draft-" + name)
        with open(draft, "w") as f:
            f.write(argv)
        os.replace(draft, os.path.join(folder, kind, name))


    def hold():
        deadline = time.monotonic() + 60
        stop = os.path.join(folder, "stop")
        while time.monotonic() < deadline and not os.path.exists(stop):
            time.sleep(0.05)


    if mode == "escape":
        helper = os.fork()
        if helper == 0:
            os.setsid()
            note("escaped")
            hold()
            os._exit(0)
        # Started only once the helper holds stdout from its own session.
        ready = os.path.join(folder, "escaped", str(helper))
        deadline = time.monotonic() + 5
        while not os.path.exists(ready) and time.monotonic() < deadline:
            time.sleep(0.01)
    note("pids")
    if mode == "eof":
        quiet = os.open(os.devnull, os.O_WRONLY)
        os.dup2(quiet, 1)
        os.dup2(quiet, 2)
    else:
        print("held", flush=True)
    hold()
    '''
)

DRIVER = textwrap.dedent(
    """\
    import asyncio, contextlib, json, os, sys, time
    from pathlib import Path

    import click
    import psutil

    from omnimarket.nodes.node_onex_setup_effect import cli_tui
    from omnimarket.nodes.node_onex_setup_effect.handlers import handler_onex_command
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
        HandlerOnexCommand,
    )

    folder = Path({folder!r})
    pids = folder / "pids"
    stand_in = str(folder / "onex")
    # Every onex run of the app and of its status read goes to the stand-in.
    handler_onex_command.onex_argv = lambda: [stand_in]
    mode = sys.argv[1]
    if "slow-launch" in sys.argv:
        # A launch still pending after its child exists: asyncio's own pipe
        # connect inside create_subprocess_exec takes a while.
        connect = asyncio.base_events.BaseEventLoop.connect_read_pipe

        async def slow_connect(self, *args, **kwargs):
            await asyncio.sleep(0.4)
            return await connect(self, *args, **kwargs)

        asyncio.base_events.BaseEventLoop.connect_read_pipe = slow_connect


    def left():
        # Every recorded stand-in still running, or exited and not reaped by us.
        # Only the pids the stand-ins recorded are looked at; a pid now used by
        # another program (its command is not the stand-in) is not counted.
        me = os.getpid()
        found = []
        for entry in pids.iterdir():
            try:
                process = psutil.Process(int(entry.name))
                status = process.status()
                if status == psutil.STATUS_ZOMBIE:
                    ours = process.ppid() == me
                else:
                    ours = stand_in in process.cmdline()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if ours:
                found.append(entry.name + ":" + status + ":" + entry.read_text())
        return found


    def started():
        return sorted(entry.read_text() for entry in pids.iterdir())


    def helpers_ready():
        # Helpers recorded by the stand-ins, alive, running the stand-in, and
        # leading their own session (so outside the run's group).
        found = set()
        for entry in (folder / "escaped").iterdir():
            pid = int(entry.name)
            try:
                process = psutil.Process(pid)
                if (
                    process.status() != psutil.STATUS_ZOMBIE
                    and stand_in in process.cmdline()
                    and os.getsid(pid) == pid
                ):
                    found.add(entry.name)
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                continue
        return found


    def clear():
        for entry in pids.iterdir():
            entry.unlink()


    async def live_once_started(count):
        for _ in range(800):
            if len(started()) >= count:
                break
            await asyncio.sleep(0.01)
        return len(left())


    @click.group()
    def _root():
        pass


    results = []
    if mode in ("quit", "unmanaged-loop"):
        rounds = int(sys.argv[2])
        earlier = set()
        for _ in range(rounds):
            clear()
            seen = {{}}

            async def quit_once_started(pilot):
                # Quit while all five start-up reads are held open.
                seen["live"] = await live_once_started(5)
                seen["started"] = started()
                seen["helpers"] = len(helpers_ready() - earlier)
                seen["registered"] = len(handler_onex_command._RUNNING)
                seen["at"] = time.monotonic()
                await pilot.press("ctrl+c")

            # The real status read: it runs onex too.
            app = cli_tui.OnexTui(root=_root)
            if mode == "quit":
                # The real terminal path: Textual's run() is asyncio.run().
                app.run(headless=True, size=(100, 30), auto_pilot=quit_once_started)
            else:
                # A loop closed by its owner without cancelling what is left.
                loop = asyncio.new_event_loop()
                loop.run_until_complete(
                    app.run_async(
                        headless=True, size=(100, 30), auto_pilot=quit_once_started
                    )
                )
                loop.close()
            results.append(
                {{
                    "started": seen.get("started", []),
                    "live": seen.get("live", 0),
                    "seconds": round(time.monotonic() - seen.get("at", 0.0), 2),
                    "running": len(handler_onex_command._RUNNING),
                    "left": left(),
                    "helpers": seen.get("helpers", 0),
                    "registered": seen.get("registered", 5),
                }}
            )
            earlier = helpers_ready()
    else:

        async def cut_off(name, argv, **kw):
            runner = HandlerOnexCommand()
            call = getattr(runner, name)
            if name == "capture":
                work = call(argv, **kw)
            else:
                work = call(argv, lambda line: None, **kw)
            began = time.monotonic()
            task = asyncio.ensure_future(asyncio.wait_for(work, {cut}))
            live = await live_once_started(1)
            helpers = len(helpers_ready())
            try:
                await task
                raised = "none"
            except TimeoutError:
                raised = "timeout"
            return {{
                "case": " ".join((name, *argv) + tuple(kw)),
                "raised": raised,
                "live": live,
                "helpers": helpers,
                "seconds": round(time.monotonic() - began, 2),
                "running": len(handler_onex_command._RUNNING),
                "left": left(),
            }}

        async def cancelled_capture():
            task = asyncio.ensure_future(HandlerOnexCommand().capture(("hold",)))
            live = await live_once_started(1)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            return {{
                "case": "cancel",
                "cancelled": task.cancelled(),
                "live": live,
                "left": left(),
            }}

        async def hung_up_capture_live():
            task = asyncio.ensure_future(
                HandlerOnexCommand().capture_live(("hold",), lambda line: None)
            )
            live = await live_once_started(1)
            handler_onex_command.stop_running()
            ended = True
            try:
                await asyncio.wait_for(asyncio.shield(task), 3)
            except TimeoutError:
                ended = False
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            return {{"case": "stop_running", "ended": ended, "live": live, "left": left()}}

        async def main():
            if mode == "escape":
                clear()
                results.append(await cut_off("capture", ("escape",)))
                return
            for name, argv, kw in (
                ("capture", ("hold",), {{}}),
                ("stream", ("hold",), {{}}),
                ("capture_live", ("hold",), {{}}),
                ("stream", ("hold",), {{"stdin": "x" * 2_000_000}}),
                ("stream", ("eof",), {{}}),
                ("capture_live", ("eof",), {{}}),
            ):
                clear()
                results.append(await cut_off(name, argv, **kw))
            clear()
            results.append(await cancelled_capture())
            clear()
            results.append(await hung_up_capture_live())

        asyncio.run(main())

    import gc

    gc.collect()
    (folder / "result.json").write_text(json.dumps(results))
    """
)

#: What a quit must never write to stderr (Q2).
_NOISE = (
    "Traceback",
    "Event loop is closed",
    "Exception ignored",
    "unclosed transport",
    "is still running",
)


def _stand_ins_alive(folder: Path) -> list[str]:
    """This test's own stand-ins and helpers still running: only the pids they
    recorded, and only while their command is still this test's stand-in."""
    mine = str(folder / "onex")
    alive = []
    for kind in ("pids", "escaped"):
        for entry in (folder / kind).iterdir():
            try:
                process = psutil.Process(int(entry.name))
                if (
                    process.status() != psutil.STATUS_ZOMBIE
                    and mine in process.cmdline()
                ):
                    alive.append(entry.name)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    return alive


def _run(
    tmp_path: Path, *argv: str, modes: dict[str, str] | None = None
) -> tuple[list[dict[str, object]], str]:
    for kind in ("pids", "escaped"):
        (tmp_path / kind).mkdir(exist_ok=True)
    (tmp_path / "modes.json").write_text(
        json.dumps({"hold": "hold", "eof": "eof", "escape": "escape"} | (modes or {}))
    )
    stand_in = tmp_path / "onex"
    stand_in.write_text(STAND_IN.format(python=sys.executable, folder=str(tmp_path)))
    stand_in.chmod(0o755)
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER.format(folder=str(tmp_path), cut=CUT))
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / "c"),
        "XDG_CONFIG_HOME": str(home / "cfg"),
    }
    try:
        done = subprocess.run(
            [sys.executable, "-W", "default", str(driver), *argv],
            env=env,
            capture_output=True,
            text=True,
            timeout=200,
            check=False,
        )
    finally:
        # Every stand-in and helper ends itself on this file; none is signalled.
        (tmp_path / "stop").write_text("")
        deadline = time.monotonic() + 5
        while _stand_ins_alive(tmp_path) and time.monotonic() < deadline:
            time.sleep(0.05)
    assert done.returncode == 0, done.stderr[-4000:]
    loaded = json.loads((tmp_path / "result.json").read_text())
    assert isinstance(loaded, list)
    return loaded, done.stderr


def _noise(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if any(n in line for n in _NOISE)]


def _seconds(result: dict[str, object]) -> float:
    seconds = result["seconds"]
    assert isinstance(seconds, float | int), result
    return float(seconds)


def _assert_quits_clean(
    results: list[dict[str, object]], stderr: str, rounds: int, most: float
) -> None:
    assert len(results) == rounds, results
    for result in results:
        # The instrument: each quit came while all five reads were held open,
        # and the liveness probe saw all five running then.
        assert result["started"] == STARTUP_READS, result
        assert result["live"] == 5, result
        assert result["left"] == [], result  # Q1
        assert result["running"] == 0, result
        assert _seconds(result) < most, result
    assert _noise(stderr) == [], stderr[-4000:]  # Q2


def test_quit_during_startup_is_clean(tmp_path: Path) -> None:
    """Q1, Q2: quit at once, 20 times, with all five start-up reads held open."""
    results, stderr = _run(tmp_path, "quit", str(QUITS))
    _assert_quits_clean(results, stderr, QUITS, BOUND)


def test_a_loop_closed_without_cancelling_leaves_no_child(tmp_path: Path) -> None:
    """Q3: the app ends its own start-up reads; it does not rely on asyncio.run."""
    results, stderr = _run(tmp_path, "unmanaged-loop", "3")
    _assert_quits_clean(results, stderr, 3, BOUND)


def test_a_quit_while_launches_are_pending(tmp_path: Path) -> None:
    """Q10: the quit comes while the reads' launches are still inside
    create_subprocess_exec (their children exist, not yet handed back), and the
    caller closes its own loop at once."""
    results, stderr = _run(tmp_path, "unmanaged-loop", "3", "slow-launch")
    for result in results:
        registered = result["registered"]
        assert isinstance(registered, int), result
        # The instrument: at the quit, some launches had not returned yet.
        assert registered < 5, result
    _assert_quits_clean(results, stderr, 3, BOUND)


def test_a_slow_cleanup_is_waited_for(tmp_path: Path) -> None:
    """Q4: the connections reads' pipes are also held outside their session, so
    their cleanup takes the whole bound while the list reads end at once."""
    results, stderr = _run(
        tmp_path, "quit", "3", modes={"models connections --json": "escape"}
    )
    for result in results:
        # Both connections reads' helpers held stdout, from their own
        # sessions, before the quit: the slow cleanup was really slow.
        assert result["helpers"] == 2, result
    _assert_quits_clean(results, stderr, 3, BOUND)


def test_a_cut_off_read_leaves_no_child_and_still_raises(tmp_path: Path) -> None:
    """Q5 to Q8: every way the TUI runs onex, cut off by a timeout or a cancel."""
    results, stderr = _run(tmp_path, "cut")
    by_case = {str(result["case"]): result for result in results}
    assert list(by_case) == [
        "capture hold",
        "stream hold",
        "capture_live hold",
        "stream hold stdin",
        "stream eof",
        "capture_live eof",
        "cancel",
        "stop_running",
    ]
    for case, result in by_case.items():
        live = result["live"]
        assert isinstance(live, int), result
        assert live >= 1, result  # the instrument saw it running
        assert result["left"] == [], result  # Q5, Q6
        if case not in ("cancel", "stop_running"):
            assert result["raised"] == "timeout", result  # Q7
            assert result["running"] == 0, result
            assert _seconds(result) < CUT + 1.5, result
    assert by_case["cancel"]["cancelled"] is True  # Q7
    assert by_case["stop_running"]["ended"] is True  # Q8
    assert _noise(stderr) == [], stderr[-4000:]  # Q5: no transport outlives the loop


def test_a_held_pipe_does_not_hold_the_cancel(tmp_path: Path) -> None:
    """Q9: a process outside the run's session keeps stdout open; the cut-off
    read still returns within the bound and closes its transport."""
    results, stderr = _run(tmp_path, "escape")
    (result,) = results
    assert result["helpers"] == 1, result  # the helper held stdout before the cut
    assert result["raised"] == "timeout", result
    assert result["left"] == [], result
    assert _seconds(result) < CUT + BOUND, result
    assert _noise(stderr) == [], stderr[-4000:]
