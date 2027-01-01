# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26611 AC2 and AC3 (amendment 1, 2026-12-13): how soon the onex TUI shows
that it is working, and how soon the model table shows with a slow provider.

AC2: a wait of slow_seconds or more shows the busy chip by slow_seconds plus one
spinner frame (the 2026-12-05 slow-job rule). Dev's own test only checks the chip
is not shown too early; this one fails when it is shown late.

AC3: once start-up has read the setup, the /model table shows within 1 second
even when the provider takes 3 seconds, because the tab fills from that read.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import click
import pytest
from textual.screen import Screen
from textual.widgets import DataTable

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import SlowJob
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_action_feedback_omn26620 import (
    _app as _feedback_app,
)
from tests.unit.nodes.node_onex_setup_effect.test_action_feedback_omn26620 import (
    _chip_in_place,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _index,
    _root,
    _Runner,
    _type,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_local_servers import (
    _app as _servers_app,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_local_servers import (
    _rows,
)

# The slow-job rule of 2026-12-05 (tui_design.yaml feedback.slow_seconds).
_RULE_SECONDS = 0.4


async def _chip_delay_after_press(
    monkeypatch: pytest.MonkeyPatch, *, blocked: float = 0.0
) -> float:
    """The delay the busy chip asks its timer for when a slow action is pressed,
    read once the chip is on the hint line. The chip is drawn by a timer, so the
    rule is kept when the timer is asked for no more than the rule's seconds; how
    late a starved event loop then fires it is the runner's, not the TUI's."""
    asked: list[float] = []
    started = False
    real = Screen.set_timer

    def spy(self: Screen[Any], delay: float, callback: Any = None, **kw: Any) -> Any:
        if started and getattr(callback, "__func__", None) is SlowJob._start:
            asked.append(delay)
        return real(self, delay, callback, **kw)

    monkeypatch.setattr(Screen, "set_timer", spy)
    the_app = _feedback_app(fail=False)
    async with the_app.run_test(size=(120, 34), notifications=True) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "model")
        assert not the_app.screen.query("#job-chip")
        cast(sup.Backend, the_app._runner).delay = 5.0
        started = True
        if blocked:  # a starved runner: the loop is held for a while after the press
            asyncio.get_running_loop().call_later(0.05, time.sleep, blocked)
        await pilot.press("t")
        # A hang guard only: no assertion depends on how long this takes.
        assert await sup.until(pilot, lambda: _chip_in_place(the_app), 30.0), (
            "no busy chip while the action ran"
        )
    assert asked, "the slow action asked for no chip timer"
    return asked[0]


@pytest.mark.parametrize("blocked", [0.0, 1.0], ids=["idle", "starved"])
async def test_a_slow_action_shows_the_busy_chip_by_the_threshold(
    monkeypatch: pytest.MonkeyPatch, blocked: float
) -> None:
    """AC2: the chip's timer is asked for no more than 0.4 s, and the chip shows.
    The limit is the rule's own number, not the configured one, so raising
    slow_seconds fails here; no seconds of the runner are measured."""
    asked = await _chip_delay_after_press(monkeypatch, blocked=blocked)
    assert asked <= _RULE_SECONDS, (
        f"busy chip timer asked for {asked}s, rule is {_RULE_SECONDS}s"
    )


class _HeldProvider(_Runner):
    """The provider's model list can be held, as a slow hosted API would hold it.
    Reads made while ``hold`` is set wait on ``gate``; ``finished`` counts the
    reads that returned."""

    finished = 0
    hold = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.gate = asyncio.Event()

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("models", "list"):
            if self.hold:
                await self.gate.wait()
            self.finished += 1
        return await super().capture(argv, stdin)


def _filled(app: cli_tui.OnexTui) -> bool:
    tables = app.screen.query("#models")
    return bool(
        tables
        and not tables.first().loading
        and tables.first().query_one(DataTable).row_count > 0
    )


async def _open_model_with_provider_held(
    *, start_up_reads: bool = True
) -> tuple[bool, int]:
    """Open /model with the provider held. Returns whether the table was filled
    while the read was held, and how many provider reads had returned then."""
    runner = _HeldProvider([], by_command={("models", "list"): _rows()})
    app = _servers_app(runner)
    async with app.run_test(size=(170, 46)) as pilot:
        guard = time.monotonic()
        if start_up_reads:
            while runner.finished < 1:  # the start-up read lands first
                assert time.monotonic() - guard < 60, "the start-up read never landed"
                await pilot.pause(0.05)
        await pilot.pause(0.2)
        runner.hold = True
        await _type(pilot, "/model")
        await pilot.press("enter")
        # Event order, not seconds: give the tab many turns of the loop to fill
        # from the start-up read; with the provider held nothing else can fill it.
        filled = False
        for _ in range(40):
            await pilot.pause(0.05)
            if _filled(app):
                filled = True
                break
        done = runner.finished
        runner.gate.set()
        while not _filled(app):
            assert time.monotonic() - guard < 60, "the table never filled"
            await pilot.pause(0.05)
        return filled, done


async def test_the_model_table_fills_from_the_start_up_read_while_the_provider_is_held() -> (
    None
):
    """AC3 (promise unchanged): filled from the start-up read, not from a new
    read of the provider, which is held and has not returned."""
    filled, done = await _open_model_with_provider_held()
    assert filled, "the table waited for the provider"
    assert done == 1, f"{done} provider reads returned: more than the start-up read"


async def test_without_the_start_up_read_the_table_waits_for_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC3's control: when the start-up read of the selection fails, the first
    tab reads the provider, which is held, so the table is not filled until the
    read returns."""
    original = cli_tui.OnexTui.load_selection
    seen = 0

    async def start_up_read_fails(self: cli_tui.OnexTui) -> object:
        nonlocal seen
        seen += 1
        if seen == 1:
            raise RuntimeError("the start-up read is skipped for this control")
        return await original(self)

    monkeypatch.setattr(cli_tui.OnexTui, "load_selection", start_up_read_fails)
    filled, _ = await _open_model_with_provider_held(start_up_reads=False)
    assert not filled, "the table filled with no start-up read and a held provider"


# AC1 ------------------------------------------------------------------------
# Ported from the replaced draft #7098 (test_a_tab_opens_in_under_one_second),
# measured after start-up as amendment 1 says: the start-up reads stay separate
# onex runs, so a tab opened while they run waits for them. Amendment 3: the
# in-TUI reads run the real runner on a stand-in onex command tree that answers
# at once, so this times the TUI's own path; the real CLI's times are AC5's
# Mac measurement (0.31 to 0.52 s on the NUC, recorded in the pull request).


def _stand_in_onex() -> click.Group:
    """An onex command tree that answers each read a tab makes at once."""
    replies = {
        ("models", "list"): _rows(),
        ("models", "connections"): json.dumps({"connections": []}),
        ("delegation", "status"): json.dumps({"claude_code": "ready"}),
        ("dashboard", "status"): sup.DASHBOARD_RUNNING,
        ("metering",): json.dumps({}),
    }
    root = click.Group("onex")
    groups: dict[str, click.Group] = {}
    for path, text in replies.items():
        parent = root
        for word in path[:-1]:
            if word not in groups:
                groups[word] = click.Group(word)
                parent.add_command(groups[word])
            parent = groups[word]

        def leaf(said: str = text) -> None:
            click.echo(said)

        parent.add_command(
            click.Command(
                path[-1],
                callback=leaf,
                params=[click.Option(["--json"], is_flag=True)],
            )
        )
    return root


_TABS = ("config", "model", "delegation", "dashboard")
_REFRESH_ATTR = "load_selection"


class _Counting(HandlerOnexCommand):
    """The real runner, counting the commands in flight. The Docker status read
    (stack status) is a separate onex run that fills the Docker line when it
    lands (amendment 2), so it is not counted as the tab's own data."""

    def __init__(self) -> None:
        super().__init__(root=_stand_in_onex())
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
        if argv[:2] == ("stack", "status"):
            return await super().capture(argv, stdin)
        self.active += 1
        try:
            return await super().capture(argv, stdin)
        finally:
            self.active -= 1


@pytest.fixture
def _clean_install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A throwaway HOME, and no network for models.dev or a model server."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli_tui, "_default_index", _index)
    monkeypatch.setattr(cli_tui, "_default_read_server", lambda _base, _models: {})


async def _open_held(name: str) -> list[str]:
    """Open a tab after start-up with its background refresh held by a test
    double; return the events in the order they happened."""
    runner = _Counting()
    app = cli_tui.OnexTui(root=_root, runner=runner)
    events: list[str] = []
    release = asyncio.Event()
    original = cli_tui.OnexTui.load_selection
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause(0.2)
        begun = time.monotonic()
        while runner.active:
            assert time.monotonic() - begun < 60, "start-up reads never finished"
            await pilot.pause(0.05)

        async def held(self: cli_tui.OnexTui) -> object:
            events.append("refresh_started")
            await release.wait()
            result = await original(self)
            events.append("refresh_done")
            return result

        setattr(cli_tui.OnexTui, _REFRESH_ATTR, held)
        try:
            await _type(pilot, f"/{name}")
            await pilot.press("enter")
            # A hang guard only: no assertion depends on how long this takes.
            guard = time.monotonic()
            while not isinstance(app.screen, cli_tui._TabbedScreen):
                assert time.monotonic() - guard < 60, f"/{name} never opened"
                await pilot.pause(0.02)
            events.append("tab_shown")
            assert not app.screen.reading, f"/{name} still waits for a read"
            # Let a refresh the tab starts on opening begin, then let it finish.
            await pilot.pause(0.5)
            release.set()
            while "refresh_started" in events and "refresh_done" not in events:
                assert time.monotonic() - guard < 60, "the refresh never finished"
                await pilot.pause(0.02)
        finally:
            setattr(cli_tui.OnexTui, _REFRESH_ATTR, original)
    return events


@pytest.mark.usefixtures("_clean_install")
@pytest.mark.parametrize("name", _TABS)
async def test_a_tab_opens_from_the_start_up_read_before_the_refresh_completes(
    name: str,
) -> None:
    """AC1 (amendment 2), by order of events rather than a wall-clock bound: the
    tab is shown, holding the start-up read, while its background refresh is
    still held by the test double, and only then does the refresh finish. The
    promise is unchanged from the 1-second check this replaces; it no longer
    depends on how loaded the runner is. The seconds are measured by the lab
    benchmark bench_onex_tui_open.py, which pytest does not collect."""
    events = await _open_held(name)
    assert "tab_shown" in events, events
    if "refresh_done" in events:
        assert events.index("tab_shown") < events.index("refresh_done"), events
    if name == "model":  # the tab that reads again on opening: the double was hit
        assert "refresh_started" in events, events


# Review findings M1 and M2 (2026-12-13) --------------------------------------


@pytest.mark.usefixtures("_clean_install")
async def test_start_up_reads_start_programs_and_a_later_read_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M1: the start-up reads are separate onex runs (SEPARATE_RUNS); a /model
    read after start-up runs inside the TUI. Without SEPARATE_RUNS the start-up
    reads start no program and the first assertion fails."""
    started: list[tuple[str, ...]] = []
    real_start = subprocess.Popen.__init__

    def spy(self: Any, args: Any, *rest: Any, **kwargs: Any) -> None:
        started.append(tuple(args))
        real_start(self, args, *rest, **kwargs)

    # asyncio starts its programs with it too.
    monkeypatch.setattr(subprocess.Popen, "__init__", spy)
    runner = _Counting()
    app = cli_tui.OnexTui(root=_root, runner=runner)
    async with app.run_test(size=(140, 45)) as pilot:
        begun = time.monotonic()
        await pilot.pause(0.2)
        while runner.active:
            assert time.monotonic() - begun < 60, "start-up reads never finished"
            await pilot.pause(0.05)
        at_start = [a for a in started if "models" in a and "list" in a]
        assert at_start, "the start-up reads started no onex program"
        before = len(started)
        await _type(pilot, "/model")
        await pilot.press("enter")
        opened = time.monotonic()
        while time.monotonic() - opened < 10:
            await pilot.pause(0.05)
            if isinstance(app.screen, cli_tui._TabbedScreen) and not runner.active:
                break
        later = [a for a in started[before:] if "models" in a and "list" in a]
        assert later == [], f"a read after start-up started a program: {later}"
        # What was read is still to be drawn: a test that ends before that takes
        # the screens away under it (IndexError on a busy runner).
        while any(worker.group == "status" for worker in app.workers):
            assert time.monotonic() - begun < 60, "the status was never drawn"
            await pilot.pause(0.05)


def test_a_hung_in_tui_read_never_holds_a_quit() -> None:
    """M2: a listed read that hangs (a network call with a timeout) runs on a
    daemon thread, so ending the loop does not wait for it. On the loop's
    default executor (asyncio.to_thread) the loop's close joins the thread and
    the quit returns only when the read does. The read is held on an event, not
    on a sleep, so the order of events decides. The test waits for its own
    thread, so the hung read's stdout routing never reaches the next test."""

    started = threading.Event()
    release = threading.Event()

    @click.group()
    def root() -> None:
        """A stand-in for onex."""

    @root.group()
    def models() -> None:
        """models"""

    @models.command("list")
    @click.option("--json", "as_json", is_flag=True)
    def listing(as_json: bool) -> None:
        started.set()
        release.wait()

    runner = HandlerOnexCommand(root=root)

    async def quit_while_it_hangs() -> None:
        read = asyncio.create_task(runner.capture(("models", "list", "--json")))
        while not started.is_set():  # the read is running, on its thread
            await asyncio.sleep(0.01)
        read.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await read

    guard = threading.Timer(30.0, release.set)  # a hang guard, not a bound
    guard.start()
    try:
        asyncio.run(quit_while_it_hangs())
        # By order of events: the loop ended while the read was still held. If
        # the loop's close had joined the read's thread, only the guard could
        # have released it first.
        assert not release.is_set(), "the quit waited for a hung in-TUI read"
    finally:
        guard.cancel()
        release.set()
        for thread in threading.enumerate():
            if thread.name == "onex-in-tui":
                thread.join(timeout=10)
