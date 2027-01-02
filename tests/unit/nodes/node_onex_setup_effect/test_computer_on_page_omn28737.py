# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28737 AC10: the terminal app shows the sentence of "On your computer" before the first
list of an account leaves. The list itself is a stand-in here; nothing leaves this machine.

Failure modes, written before the code:

  P1 the list leaves before the sentence was on the screen and answered
  P2 esc, or onex that ends while the box is open, sends the list, or onex does not end
  P3 the sentence is cut on a small window
  P4 a list that breaks off makes the saved provider look failed, or its words reach the log
  P5 two changes at once show two boxes
  P6 one of the ways to change the providers shows no sentence (/models is no command here)
  P7 a box opens when there is nothing to say
  P8 the page waits for the cloud after OK
  P9 a change that was refused shows the sentence
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from typing import Any

import pytest
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    OnexTui,
    ProviderModelsScreen,
)
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import offline
from tests.unit.nodes.node_onex_setup_effect.test_key_in_cloud_by_hand_omn27629 import (
    ADD,
    _app,
    _Commands,
    _save_a_key,
)
from tests.unit.nodes.node_onex_setup_effect.test_key_in_cloud_too_omn27629 import (
    _add,
    _backend,
    _choice,
    _seen,
    _until,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

SENTENCE = (
    "From now on, everyone in your account a-team-with-a-long-name can see this computer on "
    'the web page as "My computer 2", with its providers, their models in order and their '
    "last tests, but never a key or a server address."
)


class _FirstList:
    """Stands in for the first list: says the sentence, then sends."""

    def __init__(self) -> None:
        self.asked = 0
        self.sent = 0
        self.known = False
        self.breaks: Exception | None = None
        self.cloud_answers = threading.Event()
        self.cloud_answers.set()

    def __call__(self, tell: Callable[[str], None]) -> None:
        if self.known:
            return
        self.asked += 1
        tell(SENTENCE)
        self.sent += 1
        self.known = True
        self.cloud_answers.wait(30)
        if self.breaks is not None:
            raise self.breaks


@pytest.fixture
def first(monkeypatch: pytest.MonkeyPatch) -> _FirstList:
    made = _FirstList()
    # Without the place for it, each test fails on what it looks for.
    monkeypatch.setattr(OnexTui, "first_list", made, raising=False)
    return made


def _said(app: OnexTui) -> bool:
    return SENTENCE in _seen(app)


async def _idle(app: OnexTui, pilot: Pilot[int]) -> None:
    await _until(pilot, lambda: not getattr(app.screen, "_busy", False))
    await sup.settle(pilot)


@pytest.mark.parametrize("size", [(80, 24), (140, 40)], ids=["80x24", "140x40"])
async def test_p1_p3_the_whole_sentence_is_read_before_the_list_leaves(
    size: tuple[int, int], first: _FirstList
) -> None:
    app = sup.app(_backend())
    async with app.run_test(size=size, notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(pilot, lambda: _said(app))
        await sup.settle(pilot)
        assert first.sent == 0
        await pilot.press("enter")
        await _until(pilot, lambda: first.sent == 1)
        await _idle(app, pilot)
        assert not _said(app)
        assert app.setup_passed


async def test_p2_esc_sends_nothing_and_the_next_change_says_it_again(
    first: _FirstList,
) -> None:
    app = sup.app(_backend())
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(pilot, lambda: _said(app))
        await pilot.press("escape")
        await _until(pilot, lambda: not _said(app))
        await _idle(app, pilot)
        assert first.sent == 0
        assert app.setup_passed
        page: Any = app.screen
        page._run(lambda a: a.apply_setup((_choice(),)))
        await _until(pilot, lambda: _said(app))
        assert first.asked == 2


async def test_p2_onex_ends_with_the_box_open_and_nothing_leaves(
    first: _FirstList,
) -> None:
    app = sup.app(_backend())
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(pilot, lambda: _said(app))
        sending = app.on_page._sending
        assert sending is not None
    assert first.sent == 0
    # What asyncio.run does when onex ends: it stops what still runs.
    others = asyncio.all_tasks() - {asyncio.current_task()}
    for task in others:
        task.cancel()
    await asyncio.wait_for(asyncio.gather(*others, return_exceptions=True), 10)
    await asyncio.wait_for(asyncio.get_running_loop().shutdown_default_executor(), 10)
    assert first.sent == 0


async def test_p4_a_list_that_breaks_off_changes_nothing_here(
    first: _FirstList, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    first.breaks = RuntimeError("secret-words")
    app = sup.app(_backend())
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(pilot, lambda: _said(app))
        await pilot.press("enter")
        await _until(pilot, lambda: "RuntimeError" in caplog.text)
        await _idle(app, pilot)
        assert app.setup_passed
        assert "secret-words" not in _seen(app)
    assert "secret-words" not in caplog.text


async def test_p5_two_changes_at_once_show_one_box(first: _FirstList) -> None:
    app = sup.app(_backend())
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(pilot, lambda: _said(app))
        await asyncio.wait_for(app.computer_on_page(), 5)
        assert first.asked == 1


async def _by_the_models_window(app: OnexTui, pilot: Pilot[int]) -> None:
    await _save_a_key(app, pilot, ADD)


async def _by_first(app: OnexTui, pilot: Pilot[int]) -> None:
    await sup.start(pilot)
    app.run_worker(app.apply_model(("", "", "")))


async def _by_a_removal(app: OnexTui, pilot: Pilot[int]) -> None:
    await sup.start(pilot)
    app.run_worker(app.remove_model(sup.selection().entries[0]))


@pytest.mark.parametrize("way", [_by_the_models_window, _by_first, _by_a_removal])
async def test_p6_every_change_of_the_providers_says_it(
    way: Callable[[OnexTui, Pilot[int]], Any], first: _FirstList
) -> None:
    app = _app(_Commands())
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await way(app, pilot)
        await _until(pilot, lambda: _said(app))
        assert first.sent == 0
        await pilot.press("enter")
        await _until(pilot, lambda: first.sent == 1)
        await _until(
            pilot,
            lambda: (
                not any(isinstance(s, ProviderModelsScreen) for s in app.screen_stack)
            ),
        )


async def test_p7_nothing_opens_when_the_account_knows_this_computer(
    first: _FirstList,
) -> None:
    first.known = True
    app = sup.app(_backend())
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(pilot, lambda: getattr(app, "setup_passed", False))
        await _idle(app, pilot)
        assert not _said(app)
        assert app.on_page._sending is not None  # it was looked at


async def test_p8_the_page_does_not_wait_for_the_cloud(first: _FirstList) -> None:
    first.cloud_answers.clear()
    app = sup.app(_backend())
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(pilot, lambda: _said(app))
        await pilot.press("enter")
        await _until(pilot, lambda: first.sent == 1)
        await _idle(app, pilot)
        assert not first.cloud_answers.is_set()
        first.cloud_answers.set()


async def test_p9_a_provider_that_was_not_saved_says_nothing(
    first: _FirstList,
) -> None:
    backend = _backend(refuse=True)
    app = sup.app(backend)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _add(app, pilot, _choice())
        await _until(
            pilot, lambda: any(c[:2] == ("models", "add") for c in backend.calls)
        )
        await _idle(app, pilot)
        assert first.asked == 0
