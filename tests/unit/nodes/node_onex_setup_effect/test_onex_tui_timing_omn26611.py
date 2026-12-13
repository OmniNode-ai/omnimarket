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
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import click
import pytest
from textual.widgets import DataTable

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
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

# The event loop under a loaded test runner can be late by this much on its own;
# it is an allowance for the harness, not for the TUI.
_SCHEDULING = 0.15
# The slow-job rule of 2026-12-05 (tui_design.yaml feedback.slow_seconds).
_RULE_SECONDS = 0.4
_PROVIDER_SECONDS = 3.0
_TABLE_SECONDS = 1.0


async def _chip_after_press(monkeypatch: pytest.MonkeyPatch) -> float:
    """Seconds from pressing a slow action to the busy chip on the hint line."""
    the_app = _feedback_app(fail=False)
    async with the_app.run_test(size=(120, 34), notifications=True) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "model")
        assert not the_app.screen.query("#job-chip")
        cast(sup.Backend, the_app._runner).delay = 5.0
        loop = asyncio.get_running_loop()
        pressed = loop.time()
        await pilot.press("t")
        while not _chip_in_place(the_app):
            assert loop.time() - pressed < 6.0, "no busy chip while the action ran"
            await pilot.pause(0.02)
        return loop.time() - pressed


async def test_a_slow_action_shows_the_busy_chip_by_the_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC2: shown by 0.4 s plus one frame, never later. The limit is the rule's
    own number, not the configured one, so raising slow_seconds fails here."""
    most = _RULE_SECONDS + tui_design().spinner.frame_seconds
    shown = await _chip_after_press(monkeypatch)
    assert shown <= most + _SCHEDULING, (
        f"busy chip after {shown:.2f}s, rule is {most:.2f}s"
    )


class _SlowProvider(_Runner):
    """The provider's model list takes 3 seconds, as a slow hosted API does."""

    finished = 0

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("models", "list"):
            await asyncio.sleep(_PROVIDER_SECONDS)
            self.finished += 1
        return await super().capture(argv, stdin)


async def _table_after_open(*, start_up_reads: bool = True) -> float:
    """Seconds from opening /model, after start-up has read the setup, to a filled table."""
    runner = _SlowProvider([], by_command={("models", "list"): _rows()})
    app = _servers_app(runner)
    async with app.run_test(size=(170, 46)) as pilot:
        started = time.monotonic()
        while start_up_reads and runner.calls.count(("models", "list", "--json")) < 1:
            assert time.monotonic() - started < 5.0, "start-up never read the setup"
            await pilot.pause(0.05)
        # Let the start-up read land before the user opens the tab: on a loaded
        # runner a fixed pause can end before it does.
        while start_up_reads and runner.finished < 1:
            assert time.monotonic() - started < 30.0, "the start-up read never landed"
            await pilot.pause(0.05)
        if not start_up_reads:
            await pilot.pause(_PROVIDER_SECONDS + 0.5)
        await pilot.pause(0.2)
        await _type(pilot, "/model")
        opened = time.monotonic()
        await pilot.press("enter")
        while True:
            tables = app.screen.query("#models")
            if (
                tables
                and not tables.first().loading
                and tables.first().query_one(DataTable).row_count > 0
            ):
                return time.monotonic() - opened
            assert time.monotonic() - opened < _PROVIDER_SECONDS + 5.0, "no table"
            await pilot.pause(0.05)


async def test_the_model_table_shows_within_a_second_with_a_slow_provider() -> None:
    """AC3: filled from the start-up read, not from a new 3-second read."""
    shown = await _table_after_open()
    assert shown < _TABLE_SECONDS, f"table after {shown:.2f}s with a 3 s provider"


async def test_without_the_start_up_read_the_table_waits_for_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC3's control: when the start-up read of the selection fails, the first
    tab reads the provider again and the table takes its 3 seconds, so the
    1-second check above can fail."""
    original = cli_tui.OnexTui.load_selection
    seen = 0

    async def start_up_read_fails(self: cli_tui.OnexTui) -> object:
        nonlocal seen
        seen += 1
        if seen == 1:
            raise RuntimeError("the start-up read is skipped for this control")
        return await original(self)

    monkeypatch.setattr(cli_tui.OnexTui, "load_selection", start_up_read_fails)
    shown = await _table_after_open(start_up_reads=False)
    assert shown >= _TABLE_SECONDS, f"table after {shown:.2f}s with no start-up read"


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


async def _open_after_start_up(name: str) -> tuple[float, float]:
    """Seconds from Enter until the tab shows, and until it holds its data, once
    the start-up reads have finished."""
    runner = _Counting()
    app = cli_tui.OnexTui(root=_root, runner=runner)
    async with app.run_test(size=(140, 45)) as pilot:
        begun = time.monotonic()
        await pilot.pause(0.2)
        while runner.active:
            assert time.monotonic() - begun < 60, "start-up reads never finished"
            await pilot.pause(0.05)
        await _type(pilot, f"/{name}")
        start = time.monotonic()
        await pilot.press("enter")
        shown = 0.0
        while time.monotonic() - start < 30:
            await pilot.pause(0.02)
            now = time.monotonic() - start
            if not shown and isinstance(app.screen, cli_tui._TabbedScreen):
                shown = now
            if shown and runner.active == 0:
                return shown, now
        return shown, 30.0


@pytest.mark.usefixtures("_clean_install")
@pytest.mark.parametrize("name", _TABS)
async def test_a_tab_opens_in_under_one_second_after_start_up(name: str) -> None:
    """AC1 (amendment 2): shown, and filled with the tab's own reads, within 1 s
    of Enter; the Docker status line fills when its separate read lands. These
    times are also what AC5 records on a Mac (run with -s to print them)."""
    shown, settled = await _open_after_start_up(name)
    print(f"/{name:<10} shown {shown:5.2f}s  settled {settled:5.2f}s")
    assert shown < 1.0, f"/{name} showed after {shown:.2f}s"
    assert settled < 1.0, f"/{name} held its data after {settled:.2f}s"


# Review findings M1 and M2 (2026-12-13) --------------------------------------


@pytest.mark.usefixtures("_clean_install")
async def test_start_up_reads_start_programs_and_a_later_read_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M1: the start-up reads are separate onex runs (SEPARATE_RUNS); a /model
    read after start-up runs inside the TUI. Without SEPARATE_RUNS the start-up
    reads start no program and the first assertion fails."""
    started: list[tuple[str, ...]] = []
    real_spawn = asyncio.create_subprocess_exec

    async def spy(*args: str, **kwargs: Any) -> asyncio.subprocess.Process:
        started.append(tuple(args))
        return await real_spawn(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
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


def test_a_hung_in_tui_read_never_holds_a_quit() -> None:
    """M2: a listed read that hangs (a network call with a timeout) runs on a
    daemon thread, so ending the loop does not wait for it. On the loop's
    default executor (asyncio.to_thread) the loop's close joins the thread and
    this takes the full 3 seconds. Once timed, the test waits for its own
    thread, so the hung read's stdout routing never reaches the next test."""

    @click.group()
    def root() -> None:
        """A stand-in for onex."""

    @root.group()
    def models() -> None:
        """models"""

    @models.command("list")
    @click.option("--json", "as_json", is_flag=True)
    def listing(as_json: bool) -> None:
        time.sleep(3)

    runner = HandlerOnexCommand(root=root)

    async def quit_while_it_hangs() -> None:
        read = asyncio.create_task(runner.capture(("models", "list", "--json")))
        await asyncio.sleep(0.2)
        read.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await read

    begun = time.monotonic()
    try:
        asyncio.run(quit_while_it_hangs())
        took = time.monotonic() - begun
        assert took < 2.0, f"the quit waited {took:.2f}s for a hung in-TUI read"
    finally:
        for thread in threading.enumerate():
            if thread.name == "onex-in-tui":
                thread.join(timeout=10)
