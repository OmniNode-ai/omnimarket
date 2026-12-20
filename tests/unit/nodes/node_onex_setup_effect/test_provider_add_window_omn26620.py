# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator wants "key → test → tick models" and "adding more models later".

Failure modes (OMN-26620 AC70-71):
* Moving from key to ticks loses the window, or writes before Save.
* A refused key exposes an upstream error or permits a write.
* Editing loses ticks, adds a stored model again, or skips testing new models.
* Removing the last ready model bypasses confirmation, or Keep it changes the setup.

Failure modes of Ctrl+C on the key window (OMN-26620 AC39):
* After Save, while the key is checked, Ctrl+C quits without asking.
* A check nobody asked to save (typed, no Save) asks, or an idle window asks.
* A refused or edited key leaves the window busy, or a retried Save does not ask.
* Keep working cuts the check, or the model picker does not follow.
* A check passing while the question is open closes the question instead of the
  window, or opens the picker beneath it.
* Quit chosen does not end the app, or Esc no longer cancels the window.
"""

from __future__ import annotations

import threading
import time

import pytest
from pydantic import SecretStr

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    KeyScreen,
    ModelTuiSelection,
    ProviderModelsScreen,
    ProvidersScreen,
    QuitWhileBusyScreen,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    model_entry,
    offline,
    screen_text,
    settle,
    start,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _hosted_listing,
    _wait_for_models,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_FIRST = "qwen/qwen3.8-27b"
_NEW = "openrouter/free"


def _app(*, refused=False, last=False):
    entries = [model_entry(_FIRST)]
    if not last:
        entries.append(
            model_entry("local-model", provider="local", url="http://192.0.2.10")
        )
    backend = Backend()
    made = app(backend, chosen=lambda: ModelTuiSelection(entries=tuple(entries)))
    made._stored_key = lambda _: SecretStr("sk-or-v1-" + "x" * 20 + "da63")
    made._list_models, _ = _hosted_listing(
        outcome="rejected" if refused else "listed", message="private upstream error"
    )
    return made, backend


async def _enter(pilot, made, provider):
    await start(pilot)
    await command(pilot, "config")
    table = made.screen.query_one("#providers")
    table.move_cursor(
        row=next(i for i, k in enumerate(table.rows) if k.value == provider)
    )
    table.focus()
    await pilot.press("enter")
    await settle(pilot)


def _changes(backend):
    return [
        c
        for c in backend.calls
        if c[:2] in (("models", "add"), ("models", "remove"), ("models", "add-model"))
    ]


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_add_window_key_test_tick_save(size):
    made, backend = _app()
    async with made.run_test(size=size) as pilot:
        await _enter(pilot, made, "anthropic")
        assert "1 Key \u203a 2 Test \u203a 3 Models" in " ".join(
            screen_text(made).split()
        )
        made.screen.query_one("#ks-field").value = "sample-" + "x" * 30
        await pilot.press("enter")
        await _wait_for_models(pilot)
        shown = " ".join(screen_text(made).split())
        assert "Add Anthropic" in shown
        assert "1 Key ✓ \u203a 2 Test ✓ \u203a 3 Models" in shown
        assert "esc back · ? keys" in shown
        # Amendment 17 orders available models by name. Select the intended model by id.
        rows = made.screen.query_one("#mt-rows")
        rows.move_cursor(row=rows.get_row_index("anthropic\t" + _FIRST))
        await pilot.press("space")
        assert _changes(backend) == []
        await pilot.press("ctrl+s")
        await settle(pilot, 15)
        assert _changes(backend) == [
            ("models", "add", "anthropic", "--model", _FIRST, "--json")
        ]


async def test_add_window_saves_nothing_on_fail():
    made, backend = _app(refused=True)
    async with made.run_test(size=(80, 24)) as pilot:
        await _enter(pilot, made, "anthropic")
        window = made.screen
        window.query_one("#ks-field").value = "sample-" + "x" * 30
        await pilot.press("enter", "ctrl+s")
        await settle(pilot)
        shown = screen_text(made)
        assert "Anthropic refused this key" in shown
        assert "Nothing was saved." in shown
        assert "private upstream error" not in shown
        assert made.screen is window
        await pilot.press("escape")
        assert not _changes(backend)


async def test_add_more_models_later():
    made, backend = _app()
    async with made.run_test(size=(80, 24)) as pilot:
        await _enter(pilot, made, "openrouter")
        await _wait_for_models(pilot)
        table = made.screen.query_one("#found")
        assert [e.model_id for e in table.ticked] == [_FIRST]
        assert "Key sk-or-v1-…da63" in screen_text(made)
        await pilot.press("space", "down", "space", "ctrl+s")
        await settle(pilot, 15)
        assert _changes(backend) == [
            ("models", "add-model", "openrouter", "--model", _NEW),
            ("models", "remove", "openrouter", "--model", _FIRST),
        ]
        # Model-specific tests now record the verified receipt for reopening.
        assert (
            "models",
            "test",
            "openrouter",
            "--model",
            _NEW,
            "--json",
        ) in backend.calls


async def test_untick_last_ready_asks():
    made, backend = _app(last=True)
    async with made.run_test(size=(120, 34)) as pilot:
        await _enter(pilot, made, "openrouter")
        await _wait_for_models(pilot)
        await pilot.press("space", "ctrl+s")
        await settle(pilot)
        shown = screen_text(made)
        assert "Keep it" in shown
        assert "Remove anyway" in shown
        await pilot.press("enter")
        await settle(pilot)
        assert not _changes(backend)
        await pilot.press("ctrl+s")
        await settle(pilot)
        await pilot.click("#rm-yes")
        await settle(pilot, 15)
        assert len(_changes(backend)) == 1
        assert "--allow-last" in _changes(backend)[0]


#: Long enough for an auto check (min 8), never a real key.
_TYPED = "sample-" + "x" * 30
_QUESTION = "Stop it and quit?"


class _HeldCheck:
    """The fake key check, held in its thread until the test lets it end."""

    def __init__(self, listing):
        self._listing = listing
        self.gate = threading.Event()
        self.entered = 0
        self.ended = 0

    def __call__(self, provider, key):
        self.entered += 1
        self.gate.wait(timeout=30)
        try:
            return self._listing(provider, key)
        finally:
            self.ended += 1


def _held_app(*, refused=False):
    made, _backend = _app(refused=refused)
    held = _HeldCheck(made._list_models)
    made._list_models = held
    return made, held


async def _key_window(pilot, made, *, gap_after=None):
    """Open the key window and type the key. ``gap_after`` pauses after that many
    characters for longer than the debounce, as a starved runner does between
    two keys: the auto check then starts on a half-typed key."""
    await _enter(pilot, made, "anthropic")
    assert isinstance(made.screen, KeyScreen)
    for count, key in enumerate(_TYPED, 1):
        await pilot.press(key)
        if count == gap_after:
            await pilot.pause(0.4)


async def _save_while_checked(pilot, made, held):
    await pilot.press("enter")
    assert await until(pilot, lambda: held.entered > held.ended)


async def _checks_ended(pilot, held):
    """Every check that began has ended. A starved runner can begin a check on a
    half-typed key as well as the Save's own, and the held checks end together,
    so ``held.ended == 1`` can be stepped over; this does not count them."""
    return await until(pilot, lambda: held.entered > 0 and held.ended == held.entered)


async def _ctrl_c(pilot, made):
    await pilot.press("ctrl+c")
    await until(
        pilot, lambda: not made.is_running or _QUESTION in screen_text(made), 3.0
    )


def _is_open(made, kind):
    return any(isinstance(s, kind) for s in made.screen_stack)


async def test_save_while_checked_asks_and_keep_lets_it_finish():
    made, held = _held_app()
    try:
        async with made.run_test(size=(120, 34)) as pilot:
            await _key_window(pilot, made)
            await _save_while_checked(pilot, made, held)
            await _ctrl_c(pilot, made)
            assert made.is_running
            assert isinstance(made.screen, QuitWhileBusyScreen)
            await pilot.press("escape")
            await settle(pilot)
            assert isinstance(made.screen, KeyScreen)
            assert held.ended == 0
            held.gate.set()
            assert await until(
                pilot, lambda: isinstance(made.screen, ProviderModelsScreen)
            )
            await _wait_for_models(pilot)
            assert not _is_open(made, KeyScreen)
            assert (held.entered, held.ended) == (1, 1)
    finally:
        held.gate.set()


@pytest.mark.parametrize("answer", ["keep", "quit"])
async def test_a_check_passing_under_the_question_waits_for_the_answer(answer):
    made, held = _held_app()
    try:
        async with made.run_test(size=(120, 34)) as pilot:
            await _key_window(pilot, made)
            await _save_while_checked(pilot, made, held)
            await _ctrl_c(pilot, made)
            assert isinstance(made.screen, QuitWhileBusyScreen)
            held.gate.set()
            assert await until(pilot, lambda: held.ended == 1)
            await settle(pilot)
            assert isinstance(made.screen, QuitWhileBusyScreen)
            assert _is_open(made, KeyScreen)
            assert not _is_open(made, ProviderModelsScreen)
            if answer == "keep":
                await pilot.press("escape")
                assert await until(
                    pilot, lambda: isinstance(made.screen, ProviderModelsScreen)
                )
                await _wait_for_models(pilot)
                assert not _is_open(made, KeyScreen)
            else:
                await pilot.click("#quit-yes")
                assert await until(pilot, lambda: not made.is_running)
        if answer == "quit":
            assert made.return_code == 0
    finally:
        held.gate.set()


def _stores(backend):
    return [c for c in backend.calls if c[:2] == ("models", "add")]


@pytest.mark.parametrize(("answer", "stored"), [("keep", 1), ("quit", 0)])
async def test_a_changed_key_passing_under_the_question_is_stored_only_on_keep(
    answer, stored, monkeypatch
):
    """A provider of yours: k changes its key, which is stored when it passes.
    Counted where the store is asked for and where the command reaches onex."""
    asked = []
    store = ProvidersScreen._store_key

    def counted(screen, provider, key):
        asked.append(provider)
        store(screen, provider, key)

    monkeypatch.setattr(ProvidersScreen, "_store_key", counted)
    made, backend = _app()
    held = _HeldCheck(made._list_models)
    made._list_models = held
    try:
        async with made.run_test(size=(120, 34)) as pilot:
            await start(pilot)
            await command(pilot, "config")
            table = made.screen.query_one("#providers")
            table.move_cursor(
                row=next(i for i, k in enumerate(table.rows) if k.value == "openrouter")
            )
            table.focus()
            await pilot.press("k")
            await settle(pilot)
            assert isinstance(made.screen, KeyScreen)
            for key in _TYPED:
                await pilot.press(key)
            await _save_while_checked(pilot, made, held)
            await _ctrl_c(pilot, made)
            assert isinstance(made.screen, QuitWhileBusyScreen)
            held.gate.set()
            assert await until(pilot, lambda: held.ended == 1)
            await settle(pilot)
            assert not asked
            assert not _stores(backend)
            if answer == "keep":
                await pilot.press("escape")
                await until(pilot, lambda: bool(_stores(backend)))
                await settle(pilot, 14)
            else:
                await pilot.click("#quit-yes")
                assert await until(pilot, lambda: not made.is_running)
        assert len(asked) == stored
        assert len(_stores(backend)) == stored
    finally:
        held.gate.set()


async def test_a_check_ending_as_quit_is_chosen_stores_nothing(monkeypatch):
    """The check returns while Stop it and quit is being chosen: after the
    question closes and before the app ends, the window is on top again."""
    asked = []
    store = ProvidersScreen._store_key

    def counted(screen, provider, key):
        asked.append(provider)
        store(screen, provider, key)

    monkeypatch.setattr(ProvidersScreen, "_store_key", counted)
    made, backend = _app()
    held = _HeldCheck(made._list_models)
    made._list_models = held
    chosen = made._quit_if_chosen

    def check_ends_first(quit_now):
        held.gate.set()
        deadline = time.monotonic() + 10
        while held.ended == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        chosen(quit_now)

    made._quit_if_chosen = check_ends_first
    try:
        async with made.run_test(size=(120, 34)) as pilot:
            await start(pilot)
            await command(pilot, "config")
            table = made.screen.query_one("#providers")
            table.move_cursor(
                row=next(i for i, k in enumerate(table.rows) if k.value == "openrouter")
            )
            table.focus()
            await pilot.press("k")
            await settle(pilot)
            assert isinstance(made.screen, KeyScreen)
            for key in _TYPED:
                await pilot.press(key)
            await _save_while_checked(pilot, made, held)
            await _ctrl_c(pilot, made)
            assert isinstance(made.screen, QuitWhileBusyScreen)
            assert held.ended == 0
            await pilot.click("#quit-yes")
            assert await until(pilot, lambda: not made.is_running)
        assert held.ended == 1
        assert made.return_code == 0
        assert not asked
        assert not _stores(backend)
    finally:
        held.gate.set()


async def test_quit_chosen_while_a_save_is_checked_ends_the_app():
    made, held = _held_app()
    try:
        async with made.run_test(size=(120, 34)) as pilot:
            await _key_window(pilot, made)
            await _save_while_checked(pilot, made, held)
            await _ctrl_c(pilot, made)
            assert isinstance(made.screen, QuitWhileBusyScreen)
            await pilot.click("#quit-yes")
            assert await until(pilot, lambda: not made.is_running)
        assert made.return_code == 0
        assert held.ended == 0
    finally:
        held.gate.set()


@pytest.mark.parametrize("state", ["idle", "checked without save"])
async def test_a_window_with_no_save_asked_quits_at_once(state):
    made, held = _held_app()
    try:
        async with made.run_test(size=(120, 34)) as pilot:
            await _enter(pilot, made, "anthropic")
            assert isinstance(made.screen, KeyScreen)
            if state != "idle":
                for key in _TYPED:
                    await pilot.press(key)
                assert await until(pilot, lambda: held.entered == 1)
            await _ctrl_c(pilot, made)
            assert not made.is_running
        assert made.return_code == 0
        assert held.ended == 0
    finally:
        held.gate.set()


@pytest.mark.parametrize("starved", [False, True])
async def test_a_refused_save_asks_only_while_checked_and_a_retry_asks_again(
    starved, monkeypatch
):
    if starved:  # a typing gap longer than the debounce starts a check mid-key
        quick = cli_tui.tui_design().model_copy(update={"auto_find_seconds": 0.05})
        monkeypatch.setattr(cli_tui, "tui_design", lambda: quick)
    made, held = _held_app(refused=True)
    try:
        async with made.run_test(size=(120, 34)) as pilot:
            await _key_window(pilot, made, gap_after=10 if starved else None)
            for _ in (1, 2):  # the first Save, then the retry
                held.gate.clear()
                await _save_while_checked(pilot, made, held)
                await _ctrl_c(pilot, made)
                assert isinstance(made.screen, QuitWhileBusyScreen)
                await pilot.press("escape")
                held.gate.set()
                assert await _checks_ended(pilot, held)
                await settle(pilot)
                assert isinstance(made.screen, KeyScreen)
            await _ctrl_c(pilot, made)
            assert not made.is_running
        assert made.return_code == 0
    finally:
        held.gate.set()


async def test_a_key_edited_while_its_save_is_checked_is_not_left_busy():
    made, held = _held_app()
    try:
        async with made.run_test(size=(120, 34)) as pilot:
            await _key_window(pilot, made)
            await _save_while_checked(pilot, made, held)
            await pilot.press("y")
            await settle(pilot)
            await _ctrl_c(pilot, made)
            assert not made.is_running
        assert made.return_code == 0
    finally:
        held.gate.set()


async def test_esc_while_a_save_is_checked_closes_the_window_with_nothing():
    made, held = _held_app()
    try:
        async with made.run_test(size=(120, 34)) as pilot:
            await _key_window(pilot, made)
            await _save_while_checked(pilot, made, held)
            await pilot.press("escape")
            await settle(pilot)
            assert not _is_open(made, KeyScreen)
            below = list(made.screen_stack)
            held.gate.set()
            await until(pilot, lambda: held.ended == 1)
            await settle(pilot)
            assert list(made.screen_stack) == below
            assert not _is_open(made, ProviderModelsScreen)
            await _ctrl_c(pilot, made)
            assert not made.is_running
        assert made.return_code == 0
    finally:
        held.gate.set()
