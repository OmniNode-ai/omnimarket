# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28699: Settings closed while it reads the account never ends the terminal app.

Failure modes:
  C1  onex is closed during the read; the read then works, or fails.
  C2  Esc leaves the page during the read; the read then works, or fails.
  C3  the page goes away while it takes its old environment buttons away.
  C4  a fault that is not a closed page is swallowed, so a real one is never seen.
  C5  a switch that works ends while Esc closes the page, and skips the header
      refresh; or it ends after onex closed, and asks for one.

The read runs as a task of the test's own. As the page's worker it is cancelled
at some moment of the closing, so the fault would show only now and then. A real
switch that ends after that moment is cancelled too, and refreshes nothing.
"""

from __future__ import annotations

import asyncio
import threading
from collections import Counter
from collections.abc import Mapping
from typing import Any

import pytest
from textual.css.query import NoMatches
from textual.pilot import Pilot
from textual.worker import WorkerFailed

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.tui_settings import SettingsScreen
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    settle,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

CLOSINGS = ("onex", "esc")


def _view(_env: object, _say: object) -> Mapping[str, object]:
    return {
        "account": "sample.person@example.test",
        "environment": "dev",
        "dashboard": "dashboard.example.test",
        "environments": ["dev", "staging", "prod"],
    }


async def _until(done: Any, what: str) -> None:
    for _ in range(500):
        if done():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"waited five seconds for {what}")


async def _open(pilot: Pilot[Any], the_app: cli_tui.OnexTui) -> SettingsScreen:
    await start(pilot)
    await command(pilot, "settings")
    await settle(pilot, 6)
    page = the_app.screen
    assert isinstance(page, SettingsScreen)
    # Leaving a page stops its timer; the test's own read is the only one left.
    await _until(
        lambda: all(w.is_finished for w in the_app.workers if w.group == "settings"),
        "the page's first read",
    )
    return page


@pytest.mark.parametrize("closing", CLOSINGS)
@pytest.mark.parametrize("works", [True, False], ids=["read_works", "read_fails"])
async def test_c1_c2_a_read_that_ends_after_the_page_closed_does_nothing(
    monkeypatch: pytest.MonkeyPatch, closing: str, works: bool
) -> None:
    monkeypatch.delenv("ONEX_ENV", raising=False)
    monkeypatch.setattr(cli_tui, "settings_view", _view)
    started, go = threading.Event(), threading.Event()

    def held(env: object, say: object) -> Mapping[str, object]:
        started.set()
        assert go.wait(20)
        if works:
            return _view(env, say)
        raise RuntimeError("planted: the read failed")

    the_app = app()
    try:
        async with the_app.run_test(size=(120, 34)) as pilot:
            page = await _open(pilot, the_app)
            the_app._sign_failures["settings"] = 1
            monkeypatch.setattr(cli_tui, "settings_view", held)
            read = asyncio.create_task(page._read(None))
            await _until(started.is_set, "the read to start")
            before = page._seen
            if closing == "esc":
                await pilot.press("escape")
                await _until(lambda: not page.query("#saccount"), "the page to go")
                go.set()
                await asyncio.wait_for(read, 20)
            else:
                the_app.exit()
        assert not page.query("#saccount")
        go.set()
        await asyncio.wait_for(read, 20)
    finally:
        go.set()
    assert page._seen == before
    # The count behind "try again" is neither raised nor cleared by a page nobody sees.
    assert the_app._sign_failures == Counter({"settings": 1})


@pytest.mark.parametrize("closing", CLOSINGS)
async def test_c3_the_page_closes_while_its_environment_buttons_change(
    monkeypatch: pytest.MonkeyPatch, closing: str
) -> None:
    monkeypatch.delenv("ONEX_ENV", raising=False)
    monkeypatch.setattr(cli_tui, "settings_view", _view)
    inside, go = asyncio.Event(), asyncio.Event()

    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        page = await _open(pilot, the_app)
        buttons = page.query_one("#senvs")
        take_away = buttons.remove_children

        async def held() -> None:
            await take_away()
            inside.set()
            await go.wait()

        monkeypatch.setattr(buttons, "remove_children", held)
        read = asyncio.create_task(page._read("dev"))
        await _until(inside.is_set, "the old buttons to go")
        if closing == "esc":
            await pilot.press("escape")
            await _until(lambda: not page.query("#senvs"), "the page to go")
            go.set()
            await asyncio.wait_for(read, 20)
        else:
            the_app.exit()
    go.set()
    await asyncio.wait_for(read, 20)


@pytest.mark.parametrize("works", [True, False], ids=["read_works", "read_fails"])
async def test_c4_another_fault_on_an_open_page_is_still_raised(
    monkeypatch: pytest.MonkeyPatch, works: bool
) -> None:
    monkeypatch.delenv("ONEX_ENV", raising=False)
    monkeypatch.setattr(cli_tui, "settings_view", _view)

    def fails(_env: object, _say: object) -> Mapping[str, object]:
        raise RuntimeError("planted: the read failed")

    def broken(_text: object) -> None:
        raise NoMatches("planted: a wrong widget name")

    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        page = await _open(pilot, the_app)
        monkeypatch.setattr(cli_tui, "settings_view", _view if works else fails)
        monkeypatch.setattr(page, "_settings_note", broken)
        worker = page.run_worker(page._read(None), exit_on_error=False)
        with pytest.raises(WorkerFailed) as raised:
            await worker.wait()
        assert "a wrong widget name" in str(raised.value.error)


@pytest.mark.parametrize("closing", CLOSINGS)
async def test_c5_a_switch_not_yet_cancelled_refreshes_only_an_open_app(
    monkeypatch: pytest.MonkeyPatch, closing: str
) -> None:
    monkeypatch.delenv("ONEX_ENV", raising=False)
    monkeypatch.setattr(cli_tui, "settings_view", _view)
    started, go = threading.Event(), threading.Event()

    def held(env: object, say: object) -> Mapping[str, object]:
        started.set()
        assert go.wait(20)
        return _view(env, say)

    the_app = app()
    refreshed: list[str] = []
    try:
        async with the_app.run_test(size=(120, 34)) as pilot:
            page = await _open(pilot, the_app)
            monkeypatch.setattr(cli_tui, "settings_view", held)
            monkeypatch.setattr(
                the_app, "refresh_status_soon", lambda: refreshed.append("status")
            )
            read = asyncio.create_task(page._read("dev"))
            await _until(started.is_set, "the switch to start")
            if closing == "esc":
                await pilot.press("escape")
                await _until(lambda: not page.query("#saccount"), "the page to go")
                go.set()
                await asyncio.wait_for(read, 20)
            else:
                the_app.exit()
        go.set()
        await asyncio.wait_for(read, 20)
    finally:
        go.set()
    assert refreshed == (["status"] if closing == "esc" else [])
