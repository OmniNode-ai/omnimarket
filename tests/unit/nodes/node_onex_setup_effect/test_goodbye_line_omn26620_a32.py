# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What stands in the terminal once the onex TUI was quit (OMN-26620 AC221).

The onex TUI takes its screen away with it, and what was done, what it cost and the way
back to it went with it.

Failure modes, listed before the code:

G1  nothing is said after a task, or something is said although no task was done
G2  a task that failed counts as done
G3  a cost that nobody measured counts as $0.0000, or hides the cost that was measured
G4  a loss stands there as a saving, or as $-0.1970
G5  /resume is named for a task that is not kept on this computer
G6  the words come between an update and its restart, or under the report of a crash
G7  a page is still being read when onex is quit: what the read says stands in the terminal,
    or takes these words with it
G8  a provider charged for a task that failed, and the money is not in the sum, or not all
    of it because each part was rounded before
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import Awaitable, Callable

import click
import pytest
from click.testing import CliRunner
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    offline,
    settle,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_conversation_omn26620_a30 import (
    FAILS,
    _app,
    _ask,
    models,
)
from tests.unit.nodes.node_onex_setup_effect.test_where_the_text_went_omn26620_a32 import (
    _Onex,
    names,
)

pytestmark = pytest.mark.unit

__all__ = ["models", "names", "offline", "pytestmark"]

FREE = {"cost_usd": 0.0, "cost_measured": True, "cost_savings_usd": 0.0003}
LOSS = {"cost_usd": 0.2012, "cost_measured": True, "cost_savings_usd": -0.197}
UNKNOWN = {"cost_usd": 0.0, "cost_measured": False, "cost_savings_usd": 0.5}
SMALL = {"cost_usd": 0.00013, "cost_measured": True, "cost_savings_usd": 0.0}
SEE_ALL = "or see all costs with: onex metering"

Use = Callable[[Pilot[int]], Awaitable[None]]


def _said_after(monkeypatch: pytest.MonkeyPatch, made: OnexTui, use: Use) -> list[str]:
    """The lines in the terminal after ``onex``, with ``use`` done in it."""

    def run() -> object:
        async def all_of_it() -> None:
            async with made.run_test(size=(120, 34)) as pilot:
                await settle(pilot, 6)
                await use(pilot)

        asyncio.run(all_of_it())
        return made.return_value

    monkeypatch.setattr(made, "run", run)
    monkeypatch.setattr(cli_tui, "OnexTui", lambda **_: made)
    ended = CliRunner().invoke(cli_tui.tui_command, [])
    assert ended.exit_code == 0, ended.output
    return ended.output.splitlines()


async def _quit(pilot: Pilot[int]) -> None:
    prompt = pilot.app.screen.query_one("#prompt")
    prompt.focus()
    prompt.value = "/quit"
    await pilot.press("enter")
    assert await until(pilot, lambda: pilot.app._exit)


def _tasks(onex: _Onex, *each: dict[str, object] | None) -> Use:
    """A task for each of these, and then /quit. None stands for one that fails."""

    async def use(pilot: Pilot[int]) -> None:
        for at, metrics in enumerate(each):
            onex.result = {"metrics": metrics or {}}
            task = f"Say yes {at}" if metrics is not None else FAILS
            await _ask(
                pilot,
                task,
                lambda sent=at + 1: (
                    len(onex.sent) == sent and pilot.app._active_task is None
                ),
            )
        await _quit(pilot)

    return use


@pytest.mark.usefixtures("models")
@pytest.mark.parametrize(
    ("each", "said"),
    [
        ((), []),
        ((None,), []),
        (
            (FREE,),
            [
                "onex: 1 task done · $0.0000 spent · $0.0003 saved",
                f"Open it again with /resume in onex, {SEE_ALL}",
            ],
        ),
        (
            (UNKNOWN,),
            [
                "onex: 1 task done · cost not measured",
                f"Open it again with /resume in onex, {SEE_ALL}",
            ],
        ),
        (
            (FREE, None, LOSS, UNKNOWN),
            [
                "onex: 3 tasks done · $0.2012 spent · -$0.1967 saved · cost of 1 not measured",
                f"Open them again with /resume in onex, {SEE_ALL}",
            ],
        ),
    ],
    ids=["none", "one failed", "one", "one without a cost", "several"],
)
def test_ac221_the_tasks_are_counted_after_quitting(
    monkeypatch: pytest.MonkeyPatch,
    each: tuple[dict[str, object] | None, ...],
    said: list[str],
) -> None:
    """G1, G2, G3, G4."""
    onex = _Onex()
    assert _said_after(monkeypatch, _app(onex), _tasks(onex, *each)) == said


@pytest.mark.usefixtures("models")
@pytest.mark.parametrize(
    ("cost", "each", "said"),
    [
        (
            0.02,
            (None,),
            [
                "onex: 0 tasks done · $0.0200 spent · $0.0200 of it on failed tasks",
                "See all costs with: onex metering",
            ],
        ),
        (
            0.02,
            (FREE, None, UNKNOWN, None),
            [
                "onex: 2 tasks done · $0.0400 spent · $0.0400 of it on failed tasks"
                " · $0.0003 saved · cost of 1 not measured",
                f"Open them again with /resume in onex, {SEE_ALL}",
            ],
        ),
        (
            0.02,
            (UNKNOWN, None),
            [
                "onex: 1 task done · $0.0200 spent · $0.0200 of it on failed tasks"
                " · cost of 1 not measured",
                f"Open it again with /resume in onex, {SEE_ALL}",
            ],
        ),
        (0.00004, (None,), []),
        (
            0.00004,
            (FREE, None),
            [
                "onex: 1 task done · $0.0000 spent · $0.0003 saved",
                f"Open it again with /resume in onex, {SEE_ALL}",
            ],
        ),
        (
            0.00004,
            (UNKNOWN, None),
            [
                "onex: 1 task done · cost not measured",
                f"Open it again with /resume in onex, {SEE_ALL}",
            ],
        ),
        (
            0.00004,
            (SMALL, None),
            [
                "onex: 1 task done · $0.0002 spent",
                f"Open it again with /resume in onex, {SEE_ALL}",
            ],
        ),
    ],
    ids=[
        "nothing done",
        "several",
        "one without a cost",
        "too little to show",
        "too little to show beside one",
        "too little to show beside one without a cost",
        "too little to show and still in the sum",
    ],
)
def test_ac221_what_a_failed_task_cost_is_spent_too(
    monkeypatch: pytest.MonkeyPatch,
    cost: float,
    each: tuple[dict[str, object] | None, ...],
    said: list[str],
) -> None:
    """G3, G8: the report of a run whose answer was not taken, as ``onex delegate`` gives it."""
    charged = {"cost_usd": cost, "cost_measured": True, "cost_savings_usd": 0.0}
    ended = {"status": "failed", "response": "", "metrics": charged}
    onex = _Onex()
    onex.report = json.dumps(
        {"status": "failed", "result": {"terminal_payload": ended}}
    )
    assert _said_after(monkeypatch, _app(onex), _tasks(onex, *each)) == said


@pytest.mark.usefixtures("models")
@pytest.mark.parametrize("here_as_well", [False, True])
def test_ac221_a_task_of_the_cloud_is_found_on_its_dashboard(
    monkeypatch: pytest.MonkeyPatch, here_as_well: bool
) -> None:
    """G3, G5."""
    monkeypatch.setenv("ONEX_ENV", "dev")
    dashboard = load_sign_in_environments()[1]["dev"].dashboard
    onex = _Onex()

    async def use(pilot: Pilot[int]) -> None:
        if here_as_well:
            onex.result = {"metrics": FREE}
            await _ask(pilot, "Say yes", lambda: pilot.app._active_task is None)
        pilot.app._cloud = True
        before = len(onex.sent)
        await _ask(
            pilot,
            "Say yes there",
            lambda: len(onex.sent) > before and pilot.app._active_task is None,
        )
        await _quit(pilot)

    there = f"Open your cloud tasks again at {dashboard}"
    assert _said_after(monkeypatch, _app(onex), use) == (
        [
            "onex: 2 tasks done · $0.0000 spent · $0.0003 saved · cost of 1 not measured",
            f"Open your local tasks again with /resume in onex, {SEE_ALL}",
            there,
        ]
        if here_as_well
        else ["onex: 1 task done · cost not measured", there]
    )


@pytest.mark.usefixtures("models")
@pytest.mark.parametrize("way", ["restart", "crash"])
def test_ac221_nothing_is_said_where_onex_was_not_quit(
    monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """G6."""
    started: list[object] = []
    monkeypatch.setattr(os, "execv", lambda *args: started.append(args))
    onex = _Onex()
    made = _app(onex)

    async def use(pilot: Pilot[int]) -> None:
        onex.result = {"metrics": FREE}
        await _ask(pilot, "Say yes", lambda: pilot.app._active_task is None)
        if way == "restart":
            made.exit(cli_tui.RESTART)
        else:
            made.exit(None, return_code=1)
        assert await until(pilot, lambda: made._exit)

    assert _said_after(monkeypatch, made, use) == []
    assert bool(started) == (way == "restart")


@pytest.mark.usefixtures("models")
@pytest.mark.parametrize("ends", ["before the words", "after the words"])
def test_ac221_a_read_that_outlasts_onex_says_nothing(
    monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """G7."""
    asked, go_on, over = threading.Event(), threading.Event(), threading.Event()
    say = click.echo

    @click.group()
    def root() -> None: ...

    @root.command("metering")
    def metering() -> None:
        asked.set()
        assert go_on.wait(30)
        say("what a page wanted to know")

    def read() -> None:
        asyncio.run(HandlerOnexCommand(root).capture(("metering",)))
        over.set()

    def end_the_read() -> None:
        go_on.set()
        assert over.wait(30)

    onex = _Onex()

    async def use(pilot: Pilot[int]) -> None:
        onex.result = {"metrics": FREE}
        await _ask(
            pilot,
            "Say yes",
            lambda: len(onex.sent) == 1 and pilot.app._active_task is None,
        )
        threading.Thread(target=read, daemon=True).start()
        assert await until(pilot, asked.is_set)
        await _quit(pilot)

    def echo(line: object) -> None:
        if ends == "before the words":
            end_the_read()
        say(line)
        if ends == "after the words":
            end_the_read()

    monkeypatch.setattr(click, "echo", echo)
    assert _said_after(monkeypatch, _app(onex), use) == [
        "onex: 1 task done · $0.0000 spent · $0.0003 saved",
        f"Open it again with /resume in onex, {SEE_ALL}",
    ]
