# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The onex TUI answers every action quickly and always shows it is working.

Measured on dev with the real runner and a throwaway HOME, each start of a new
`onex` program took 2.3 to 3.2 s before /config, /model, /delegation or
/dashboard showed, and 5 s or more until the tab held its data.

Failure modes:
  S1. A TUI action starts a new `onex` program instead of running in the
      running TUI (AC1).
  S2. /config, /model, /delegation or /dashboard takes 1 second or more to
      show and fill (AC1).
  S3. An action that waits shows no spinner and no step name within 0.2 s, or
      Esc does not cancel it (AC2).
  S4. /model waits for a slow provider before it shows any table (AC3).
"""

from __future__ import annotations

import asyncio
import stat
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Static

from omnimarket.handlers.model_catalog import ModelsDevIndex
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import ModelTable
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    DashboardScreen,
    ModelPickScreen,
    ModelTuiStatus,
    OnexTui,
    _TabbedScreen,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _index,
    _root,
    _selected_rows,
)

pytestmark = pytest.mark.unit

_TABS = ("config", "model", "delegation", "dashboard")
#: The frames the live line draws from (the design file's, not a copy).
_FRAMES = tui_design().activity.frames


@pytest.fixture(autouse=True)
def _clean_install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A throwaway HOME, and no network for models.dev or a model server."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli_tui, "_default_index", _index)
    monkeypatch.setattr(cli_tui, "_default_read_server", lambda _base, _models: {})


async def _type[T](pilot: Pilot[T], text: str) -> None:
    names = {" ": "space", "/": "slash", "-": "minus"}
    for key in text:
        await pilot.press(names.get(key, key))


class _Spy:
    """Counts the `onex` programs the real runner starts (async and sync)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started: list[tuple[str, ...]] = []
        self._depth = 0
        real_async = asyncio.create_subprocess_exec
        real_run = subprocess.run
        real_popen = subprocess.Popen

        async def spy_async(*args: str, **kwargs: Any) -> asyncio.subprocess.Process:
            self.started.append(args)
            return await real_async(*args, **kwargs)

        def spy_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
            cmd = args[0] if args else kwargs.get("args", ())
            self.started.append(tuple(cmd) if not isinstance(cmd, str) else (cmd,))
            self._depth += 1
            try:
                return real_run(*args, **kwargs)
            finally:
                self._depth -= 1

        def spy_popen(*args: Any, **kwargs: Any) -> subprocess.Popen[Any]:
            if self._depth == 0:
                cmd = args[0] if args else kwargs.get("args", ())
                self.started.append(tuple(cmd) if not isinstance(cmd, str) else (cmd,))
            return real_popen(*args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", spy_async)
        monkeypatch.setattr(subprocess, "run", spy_run)
        monkeypatch.setattr(subprocess, "Popen", spy_popen)


class _Counting(HandlerOnexCommand):
    """The real runner, counting the commands in flight."""

    def __init__(self) -> None:
        super().__init__()
        self.active = 0

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        self.active += 1
        try:
            return await super().stream(argv, emit, stdin)
        finally:
            self.active -= 1

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        self.active += 1
        try:
            return await super().capture(argv, stdin)
        finally:
            self.active -= 1


async def _open(name: str, runner: _Counting) -> tuple[float, float]:
    """Seconds from Enter until the tab shows, and until it holds its data, with
    the command typed as soon as the TUI is up (the worst case)."""
    app = OnexTui(root=_root, runner=runner)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, f"/{name}")
        start = time.monotonic()
        await pilot.press("enter")
        shown = 0.0
        while time.monotonic() - start < 30:
            await pilot.pause(0.02)
            now = time.monotonic() - start
            if not shown and isinstance(app.screen, _TabbedScreen):
                shown = now
            if shown and runner.active == 0:
                return shown, now
        return shown, 30.0


@pytest.mark.parametrize("name", _TABS)
async def test_a_tab_runs_its_commands_in_the_running_tui(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC1 / S1: no new onex program for any read the four tabs make."""
    spy = _Spy(monkeypatch)
    await _open(name, _Counting())
    onex = [cmd for cmd in spy.started if cmd and Path(cmd[0]).name == "onex"]
    assert onex == []


@pytest.mark.parametrize("name", _TABS)
async def test_a_tab_opens_in_under_one_second(
    name: str, record_property: Callable[[str, object], None]
) -> None:
    """AC1 / S2: shown and filled, from Enter, over 2 s on dev. The times are
    the AC5 measurement: run with ``-s`` (or ``--junitxml``) on a clean install
    to read them."""
    shown, settled = await _open(name, _Counting())
    record_property(f"{name}_shown_seconds", round(shown, 2))
    record_property(f"{name}_settled_seconds", round(settled, 2))
    print(f"/{name:<10} shown {shown:5.2f}s  settled {settled:5.2f}s")
    assert shown < 1.0, f"/{name} showed after {shown:.2f}s"
    assert settled < 1.0, f"/{name} held its data after {settled:.2f}s"


# AC2 ------------------------------------------------------------------------


async def _status() -> ModelTuiStatus:
    return ModelTuiStatus(model="Qwen3.8-27B", delegation="off")


class _Slow:
    """A runner whose commands take ``seconds``; the rest answer at once."""

    def __init__(
        self,
        slow: Callable[[tuple[str, ...]], bool],
        seconds: float = 30,
        by_command: dict[tuple[str, ...], str] | None = None,
    ) -> None:
        self._slow = slow
        self._seconds = seconds
        self._by_command = by_command or {}
        self.calls: list[tuple[str, ...]] = []
        self.cancelled: list[tuple[str, ...]] = []

    async def _answer(self, argv: tuple[str, ...]) -> str:
        self.calls.append(argv)
        if self._slow(argv):
            try:
                await asyncio.sleep(self._seconds)
            except asyncio.CancelledError:
                self.cancelled.append(argv)
                raise
        return self._by_command.get(argv[:2], "")

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        return 0, await self._answer(argv), ""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        for line in (await self._answer(argv)).splitlines():
            emit(line)
        return 0

    def in_terminal(self, argv: tuple[str, ...]) -> int:
        return 0


def _live_line(app: OnexTui) -> str:
    """The live line under the log, empty while it is hidden."""
    live = app.screen_stack[0].query_one("#activity", Static)
    return str(live.render()) if live.display else ""


def _tab_line(app: OnexTui, note: str) -> str:
    return str(app.screen.query_one(note, Static).render())


async def _wait_for[T](
    pilot: Pilot[T], seen: Callable[[], bool], seconds: float
) -> float | None:
    """Seconds until ``seen`` holds, or None if it does not within ``seconds``."""
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        if seen():
            return time.monotonic() - start
        await pilot.pause(0.01)
    return None


def _spinning(line: str, step: str) -> bool:
    return any(frame in line for frame in _FRAMES) and step in line


async def test_a_slow_command_shows_a_spinner_and_its_step_then_esc_cancels() -> None:
    """AC2 / S3: a palette command that waits."""
    runner = _Slow(lambda argv: argv[:1] == ("doctor",))
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "/doctor")
        await pilot.press("enter")
        took = await _wait_for(pilot, lambda: _spinning(_live_line(app), "doctor"), 0.2)
        assert took is not None, f"no spinner with the step name: {_live_line(app)!r}"
        assert "esc to cancel" in _live_line(app)
        await pilot.press("escape")
        await pilot.pause()
        assert runner.cancelled == [("doctor",)]
        assert _live_line(app) == ""


async def test_opening_a_tab_that_waits_shows_a_spinner_and_esc_cancels() -> None:
    """AC2 / S3: the first read of the setup is slow."""
    runner = _Slow(lambda argv: argv[:2] == ("models", "list"))
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "/model")
        await pilot.press("enter")
        took = await _wait_for(pilot, lambda: _spinning(_live_line(app), "Model"), 0.2)
        assert took is not None, f"no spinner with the step name: {_live_line(app)!r}"
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, _TabbedScreen)
        assert _live_line(app) == ""


async def test_a_tab_action_that_waits_shows_a_spinner_and_esc_cancels() -> None:
    """AC2 / S3: starting the dashboard from its tab."""
    runner = _Slow(lambda argv: argv[:2] == ("dashboard", "start"))
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "/dashboard")
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, DashboardScreen)
        await pilot.press("s")
        took = await _wait_for(
            pilot, lambda: _spinning(_tab_line(app, "#bnote"), "start"), 0.2
        )
        assert took is not None, f"no spinner: {_tab_line(app, '#bnote')!r}"
        assert "esc to cancel" in _tab_line(app, "#bnote")
        await pilot.press("escape")
        await pilot.pause()
        assert runner.cancelled == [("dashboard", "start", "--json")]
        assert "esc to cancel" not in _tab_line(app, "#bnote")
        assert isinstance(app.screen, DashboardScreen)  # Esc stopped the action only


# AC3 ------------------------------------------------------------------------


async def test_the_model_list_opens_from_saved_data_and_refreshes_in_the_background() -> (
    None
):
    """AC3 / S4: the live models.dev read takes 3 seconds."""
    slow_seconds = 3.0

    def slow_index() -> ModelsDevIndex:
        time.sleep(slow_seconds)
        return _index()

    runner = _Slow(lambda _argv: False, by_command=_selected_rows(connection=False))
    app = OnexTui(root=_root, runner=runner, load_status=_status, load_index=slow_index)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "/model")
        start = time.monotonic()
        await pilot.press("enter")
        await _wait_for(
            pilot,
            lambda: (
                isinstance(app.screen, ModelPickScreen)
                and bool(app.screen.query_one("#models", ModelTable).entries)
            ),
            slow_seconds + 3,
        )
        took = time.monotonic() - start  # Enter is part of the wait
        assert took < 1.0, f"the table showed after {took:.2f}s"
        before = {
            e.model_id: e.input_usd_per_million
            for e in app.screen.query_one("#models", ModelTable).entries
        }
        assert "qwen/qwen3.8-27b" in before
        assert before["qwen/qwen3.8-27b"] is None  # the saved copy has no price yet
        # The refresh lands once the slow read finishes, without a keypress.
        landed = await _wait_for(
            pilot,
            lambda: any(
                e.input_usd_per_million is not None
                for e in app.screen.query_one("#models", ModelTable).entries
            ),
            slow_seconds + 3,
        )
        assert landed is not None, "the background refresh never filled the table"
        assert time.monotonic() - start >= slow_seconds - 0.5


# Esc on real commands (finding 4) ------------------------------------------


async def test_esc_stops_a_subprocess_command_not_just_its_wait(
    tmp_path: Path,
) -> None:
    """AC2 / S3: Esc on a command running as a subprocess must kill it.

    A stand-in script sleeps then writes a marker. HandlerOnexCommand spawns it
    as a subprocess (doctor is not in_process). After Esc the process group is
    killed so the marker never appears.

    Controls: fails without the Esc press, fails if os.killpg is neutered."""
    marker = tmp_path / "esc_marker"
    script = tmp_path / "onex"
    script.write_text(
        "#!/usr/bin/env bash\nsleep 2\nprintf done > " + str(marker) + "\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    runner = HandlerOnexCommand(root=_root)
    runner._onex = str(script)
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "/doctor")
        await pilot.press("enter")
        took = await _wait_for(pilot, lambda: _spinning(_live_line(app), "doctor"), 1.0)
        assert took is not None, f"no spinner: {_live_line(app)!r}"
        await pilot.press("escape")
        await asyncio.sleep(3.0)
        assert not marker.exists(), "command kept running after Esc"


async def test_esc_test_negative_control_no_esc(tmp_path: Path) -> None:
    """N1 control: without Esc the marker IS written."""
    marker = tmp_path / "marker"
    script = tmp_path / "onex"
    script.write_text(
        "#!/usr/bin/env bash\nsleep 0.3\nprintf done > " + str(marker) + "\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    runner = HandlerOnexCommand(root=_root)
    runner._onex = str(script)
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "/doctor")
        await pilot.press("enter")
        await asyncio.sleep(1.5)
        assert marker.exists(), "positive control: command should have finished"


# Spy positive control (finding 5) ------------------------------------------


def test_spy_sees_synchronous_spawns_positive_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The spy must catch subprocess.run and Popen so it can prove no tab
    starts a new onex program.  Without this, _Spy's assert [] is vacuous."""
    spy = _Spy(monkeypatch)
    subprocess.run(["true"], check=False)
    assert len(spy.started) == 1, "spy did not see subprocess.run"
    spy.started.clear()
    subprocess.Popen(["true"]).wait()
    assert len(spy.started) == 1, "spy did not see subprocess.Popen"


# Finding 6: tabs open while a delegated task runs -------------------------


@pytest.mark.parametrize("name", _TABS)
async def test_a_tab_opens_while_a_delegated_task_runs(name: str) -> None:
    """Finding 6: on dev, tabs opened while a task ran. The branch must keep
    that behaviour so the user can browse setup without cancelling a task."""
    runner = _Slow(
        lambda argv: argv[:1] == ("delegate",),
        seconds=30,
        by_command={("delegate",): '{"result":{"response":"ok"}}'},
    )
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "hello")
        await pilot.press("enter")
        await pilot.pause(0.1)
        await _type(pilot, f"/{name}")
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, _TabbedScreen), (
            f"/{name} did not open while a delegated task was running"
        )


# N2: palette commands during a task ----------------------------------------


async def test_a_palette_command_runs_while_a_delegated_task_runs() -> None:
    """N2: /doctor must run even when a delegated task is in progress."""
    runner = _Slow(
        lambda argv: argv[:1] == ("delegate",),
        seconds=30,
        by_command={("delegate",): '{"result":{"response":"ok"}}'},
    )
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "hello")
        await pilot.press("enter")
        await pilot.pause(0.1)
        await _type(pilot, "/doctor")
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert ("doctor",) in runner.calls, (
            "/doctor was refused while a delegated task was running"
        )


# Finding 3: spinner through the reread ------------------------------------


async def test_spinner_stays_on_during_post_action_reread() -> None:
    """Finding 3: the spinner timer must keep ticking through load_selection
    after the action completes; on 79a1abe1 it was stopped before the reread."""
    spinner_alive_during_reread = False
    real_load: Callable[..., Any] | None = None

    async def slow_load(*args: Any, **kwargs: Any) -> Any:
        nonlocal spinner_alive_during_reread
        assert real_load is not None
        spinner_alive_during_reread = screen._spinner is not None
        await asyncio.sleep(0.3)
        return await real_load(*args, **kwargs)

    runner = _Slow(lambda _: False)
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "/dashboard")
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, DashboardScreen)
        screen = app.screen
        real_load = app.load_selection
        app.load_selection = slow_load  # type: ignore[assignment]
        await pilot.press("s")
        await pilot.pause(0.5)
        assert spinner_alive_during_reread, (
            "spinner timer stopped before load_selection finished"
        )


# N3: exit_on_error=False for tab-open during a task -----------------------


async def test_tab_error_during_task_does_not_exit_the_tui() -> None:
    """N3: a tab read error while a task runs must not crash the whole TUI."""
    runner = _Slow(
        lambda argv: argv[:1] == ("delegate",),
        seconds=30,
        by_command={("delegate",): '{"result":{"response":"ok"}}'},
    )
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "hello")
        await pilot.press("enter")
        await pilot.pause(0.1)

        async def broken_tab(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("simulated tab read error")

        app.tab_screen = broken_tab  # type: ignore[assignment]
        await _type(pilot, "/model")
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert app.return_code is None, (
            f"TUI exited with code {app.return_code} instead of staying up"
        )


# N4: Esc during reread must not show stale selection ----------------------


async def test_esc_during_reread_does_not_show_stale_selection() -> None:
    """N4: after a successful action, Esc during load_selection must not draw
    the pre-action selection table."""
    showed_selection = False

    async def slow_load(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(30)

    runner = _Slow(lambda _: False)
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "/dashboard")
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, DashboardScreen)
        screen = app.screen
        real_show = screen._show_selection

        def spy_show() -> None:
            nonlocal showed_selection
            showed_selection = True
            real_show()

        screen._show_selection = spy_show  # type: ignore[assignment]
        app.load_selection = slow_load  # type: ignore[assignment]
        await pilot.press("s")
        await pilot.pause(0.2)
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert not showed_selection, "stale selection was drawn after Esc during reread"


# M1: Esc cancels the command, not the delegate (X1) -------------------------


async def test_m1_esc_cancels_command_not_delegate() -> None:
    """M1 / X1: Esc during a palette command started under a delegated task
    must cancel the command first, not the delegate."""
    runner = _Slow(
        lambda _argv: True,
        seconds=30,
        by_command={("delegate",): '{"result":{"response":"ok"}}'},
    )
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "hello")
        await pilot.press("enter")
        await pilot.pause(0.1)
        await _type(pilot, "/doctor")
        await pilot.press("enter")
        took = await _wait_for(pilot, lambda: ("doctor",) in runner.calls, 1.0)
        assert took is not None, "/doctor did not start"
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert ("doctor",) in runner.cancelled, "Esc did not cancel the command"
        assert ("delegate", "hello", "--json") not in runner.cancelled, (
            "Esc cancelled the delegate instead of the command (M1)"
        )
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert ("delegate", "hello", "--json") in runner.cancelled, (
            "second Esc did not cancel the delegate"
        )


# M2: second palette command refused (X7) ------------------------------------


async def test_m2_second_command_refused_while_one_runs() -> None:
    """M2 / X7: a second palette command during a task must be refused with
    a visible note, not silently cancel the first."""
    runner = _Slow(
        lambda _argv: True,
        seconds=30,
        by_command={("delegate",): '{"result":{"response":"ok"}}'},
    )
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "hello")
        await pilot.press("enter")
        await pilot.pause(0.1)
        await _type(pilot, "/doctor")
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert ("doctor",) in runner.calls, "/doctor did not start"
        runner.calls.clear()
        await _type(pilot, "/doctor")
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert ("doctor",) not in runner.calls, (
            "a second command started while the first was still running (M2)"
        )
        assert ("doctor",) not in runner.cancelled, (
            "the first command was silently cancelled by the second (M2)"
        )


# M3: Esc during reread runs subclass redraw (X4) ----------------------------


async def test_m3_esc_during_reread_runs_subclass_show_selection() -> None:
    """M3 / X4: after a successful tab action, Esc during the reread must
    still run _show_selection() so every subclass override fires."""
    showed = False
    call_count = 0

    runner = _Slow(lambda _argv: False)
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "/dashboard")
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, DashboardScreen)
        screen = app.screen

        real_show = screen._show_selection

        def spy_show() -> None:
            nonlocal showed
            showed = True
            real_show()

        screen._show_selection = spy_show  # type: ignore[assignment]

        real_load = app.load_selection

        async def counting_load(*args: Any, **kwargs: Any) -> Any:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                await asyncio.sleep(30)
            return await real_load(*args, **kwargs)

        app.load_selection = counting_load  # type: ignore[assignment]
        await pilot.press("s")
        await pilot.pause(0.2)
        await pilot.press("escape")
        await _wait_for(pilot, lambda: showed, 3.0)
        assert showed, (
            "_show_selection() never ran after Esc during the reread; "
            "every subclass override is skipped (M3)"
        )


# P1: Esc during the post-action reread must not lock the tab ----------------


async def test_p1_esc_during_reread_does_not_lock_the_tab() -> None:
    """P1 / Y1: Esc during the post-action reread must not keep the tab busy.
    The deferred reread runs without holding _busy, so a further Esc closes
    the tab.  Fails on 55ce3d9a: _busy stays True while _finish_reread hangs,
    and the second Esc cancels the already-finished tab-action group."""
    runner = _Slow(lambda _: False)
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "/dashboard")
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, DashboardScreen)
        screen = app.screen

        async def hung_load(*args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(300)

        app.load_selection = hung_load  # type: ignore[assignment]
        await pilot.press("s")
        await pilot.pause(0.2)
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert not screen._busy, "tab is locked during the deferred reread (P1)"
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert not isinstance(app.screen, DashboardScreen), (
            "Esc did not close the tab after the deferred reread (P1)"
        )


# P2: Esc on a palette command under a task writes a cancelled note ----------


async def test_p2_esc_on_command_under_task_writes_cancelled_note() -> None:
    """P2 / X1: Esc on a palette command started under a delegated task must
    write 'cancelled after Ns', as the task path does.  Fails on 55ce3d9a:
    _command_then_restore has no CancelledError branch, so the output ends at
    '$ onex doctor' with no cancelled line."""
    runner = _Slow(
        lambda _argv: True,
        seconds=30,
        by_command={("delegate",): '{"result":{"response":"ok"}}'},
    )
    writes: list[str] = []
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        real_write = app._write

        def spy_write(text: object) -> object:
            writes.append(str(text))
            return real_write(text)

        app._write = spy_write  # type: ignore[assignment]
        await _type(pilot, "hello")
        await pilot.press("enter")
        await pilot.pause(0.1)
        await _type(pilot, "/doctor")
        await pilot.press("enter")
        took = await _wait_for(pilot, lambda: ("doctor",) in runner.calls, 1.0)
        assert took is not None, "/doctor did not start"
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert ("doctor",) in runner.cancelled, "Esc did not cancel the command"
        assert any("cancelled" in w for w in writes), (
            f"no 'cancelled' note after Esc on a command under a task (P2); "
            f"writes: {writes}"
        )


# P3: command survives delegate end ------------------------------------------


async def test_p3_command_survives_delegate_end() -> None:
    """P3 / Y2: once the delegate ends while a command still runs, the live
    line must stay visible, a second command must be refused, and Esc must
    cancel the running command.  Fails on 55ce3d9a: _guarded's finally hides
    the live line when _active_task ends, regardless of _active_command."""
    calls: list[tuple[str, ...]] = []
    cancelled: list[tuple[str, ...]] = []
    doctor_started = asyncio.Event()

    class _ShortDelegate:
        """Delegate waits for doctor to start, then finishes; doctor hangs."""

        async def capture(
            self, argv: tuple[str, ...], stdin: str | None = None
        ) -> tuple[int, str, str]:
            calls.append(argv)
            if argv[:1] == ("delegate",):
                try:
                    await doctor_started.wait()
                    await asyncio.sleep(0.3)
                except asyncio.CancelledError:
                    cancelled.append(argv)
                    raise
                return 0, '{"result":{"response":"ok"}}', ""
            return 0, "", ""

        async def stream(
            self,
            argv: tuple[str, ...],
            emit: Callable[[str], None],
            stdin: str | None = None,
        ) -> int:
            calls.append(argv)
            doctor_started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.append(argv)
                raise
            return 0

        def in_terminal(self, argv: tuple[str, ...]) -> int:
            return 0

    runner = _ShortDelegate()
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 45)) as pilot:
        await _type(pilot, "hello")
        await pilot.press("enter")
        await pilot.pause(0.1)
        await _type(pilot, "/doctor")
        await pilot.press("enter")
        took = await _wait_for(pilot, lambda: ("doctor",) in calls, 1.0)
        assert took is not None, "/doctor did not start"
        await _wait_for(pilot, lambda: app._active_task is None, 3.0)
        assert app._active_task is None, "delegate did not finish"
        assert _live_line(app) != "", (
            "live line disappeared while command is still running (P3)"
        )
        calls.clear()
        await _type(pilot, "/doctor")
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert ("doctor",) not in calls, (
            "a second command was accepted after delegate ended (P3)"
        )
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert ("doctor",) in cancelled, "Esc did not cancel the running command (P3)"
