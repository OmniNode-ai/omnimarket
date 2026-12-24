"""OMN-26620: keys typed right after Enter (real-terminal replay, 2026-11-25:
separate keystrokes with no pause between them).

  K1  /model, Enter, Tab, Tab: the Tabs reach the main screen before the
      Model tab opens, so the user ends on Model instead of Dashboard.
  K2  /dashboard, Enter, Esc, /delegation, Enter: the Esc reaches the main
      screen, Dashboard opens afterwards and swallows the next command.
  K3  a key that comes while a page is on top and not drawn yet: Tab on
      Providers, Delegation, Dashboard and Docker, and ? on /resume, ended onex.
  K4  a page change cut off by the next one ended onex without a word.
  K5  Tab acts at once, ahead of a key still on its way through the page: "r" and
      Tab on Docker ran the refresh of Providers, not drawn yet, and onex ended.
  K6  what a page draws "after the refresh" was drawn after the page had gone, and
      onex ended: a tab left within a moment of opening.
  K7  the cause of K1, K2 and K5: a key was sent on while the one before it was still
      on its way through the page, or what that one opened was not there yet.
  K8  a read that landed while its page was taken down, part by part, ended onex.
  K9  onex closed in the first instant of a task: Python wrote on the terminal that
      two coroutines were never awaited.
"""

from __future__ import annotations

import asyncio
import gc
import time
import warnings
from collections.abc import Awaitable, Callable
from inspect import markcoroutinefunction
from typing import Any

import pytest
from textual import events
from textual.css.query import NoMatches
from textual.pilot import Pilot
from textual.screen import Screen
from textual.widgets import DataTable, Input
from textual.widgets._toast import Toast

from omnimarket.nodes.node_onex_setup_effect import cli_tui, tui_app
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    DashboardScreen,
    DelegationScreen,
    DockerScreen,
    KeyScreen,
    KeysScreen,
    ModelPickScreen,
    ModelTuiStatus,
    OnexTui,
    ProvidersScreen,
    QuitWhileBusyScreen,
    SettingsScreen,
    SignInScreen,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _root,
    _Runner,
    _selected_rows,
)

pytestmark = pytest.mark.timeout(60)

_NAMED = {"\r": "enter", "\t": "tab", "\x1b": "escape", "/": "slash"}
_CHARS = {"question_mark": "?", "slash": "/"}


@pytest.fixture(autouse=True)
def _hold_until_the_command_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests judge the order the held keys replay in, not the one second
    after which the app lets held keys through unasked. On a loaded runner
    /dashboard takes longer than that second to open, the timer released Esc to
    the main screen, and the main screen swallowed it (Tests (Split 5/20)).
    The keys still go through the moment the command has answered."""
    monkeypatch.setattr(cli_tui, "_HOLD_SECONDS", 60.0)


async def _status() -> ModelTuiStatus:
    return ModelTuiStatus(models=2, delegation="off")


def _burst(app: OnexTui, keys: str) -> None:
    """Every key queued at once, as a terminal delivers fast typing: nothing
    is handled between them."""
    for char in keys:
        app.post_message(events.Key(_NAMED.get(char, char), char))


def _app() -> OnexTui:
    return OnexTui(
        root=_root,
        runner=_Runner([], by_command=_selected_rows(connection=False)),
        load_status=_status,
    )


def _settled(app: OnexTui) -> bool:
    """The page on top is drawn and every page that was left is gone. A test that ends
    before that ends the app in the middle of a page change."""
    held = {node for node in app._registry if isinstance(node, Screen)}
    return app.screen.is_mounted and held == set(app.screen_stack)


async def _until(
    app: OnexTui, pilot: Pilot[Any], done: Callable[[], bool], seconds: float
) -> None:
    """Wait until ``done``. An app that ended is not waited for, and the page change it
    ended in is dropped: it would hide the reason, which ``run_test`` raises."""
    loop = asyncio.get_running_loop()
    until = loop.time() + seconds
    while app._running and not done() and loop.time() < until:
        await pilot.pause(0.01)
    if not app._running:
        app._next_callbacks.clear()


async def _run(keys: str, want: type) -> object:
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        _burst(app, keys)
        # A loaded runner opens screens later than a fixed count of pauses
        # allows (Tests (Split 13/20) read the main screen before the second
        # screen of K2 had opened): wait, up to twenty seconds of wall time,
        # until the screen the keys lead to is up, then until it has held still
        # for 12 pauses in a row. A swallowed command never opens it.
        await _until(app, pilot, lambda: isinstance(app.screen, want), 20.0)
        held, seen = 0, app.screen
        for _ in range(400):
            await pilot.pause(0.01)
            if app.screen is seen:
                held += 1
                if held >= 12:
                    break
            else:
                held, seen = 0, app.screen
        # The page that was left is taken down after the next one shows. An app that
        # ends in the middle of it raises the cancelled wait here (cold, loaded runner,
        # 2026-12-23); in a real run Textual drops it.
        await _until(app, pilot, lambda: _settled(app), 20.0)
        return app.screen


async def test_tabs_typed_right_after_enter_move_between_tabs() -> None:
    """K1."""
    assert isinstance(await _run("/model\r\t\t", DashboardScreen), DashboardScreen)


async def test_esc_and_a_command_typed_right_after_enter() -> None:
    """K2."""
    assert isinstance(
        await _run("/dashboard\r\x1b/delegation\r", DelegationScreen), DelegationScreen
    )


async def test_a_command_after_esc_waits_until_the_tab_has_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K2 on a loaded runner: Esc takes its time on its way through the Dashboard.
    The keys after it were replayed once the screen had refreshed, while the Dashboard
    was still open, and it swallowed the "/" of the next command (Tests (Split 5/20):
    the rest was run as a task). They wait for the tab to close."""

    async def slow(self: DashboardScreen, event: events.Key) -> None:
        await asyncio.sleep(0.5)

    monkeypatch.setattr(DashboardScreen, "on_key", slow, raising=False)
    assert isinstance(
        await _run("/dashboard\r\x1b/delegation\r", DelegationScreen), DelegationScreen
    )


@pytest.mark.parametrize(
    ("page", "key", "then"),
    [
        ("config", "tab", ModelPickScreen),
        ("delegation", "shift+tab", ModelPickScreen),
        ("dashboard", "tab", DockerScreen),
        ("docker", "tab", ProvidersScreen),
        ("resume", "question_mark", KeysScreen),
    ],
)
async def test_a_key_typed_as_a_page_opens_waits_until_it_is_drawn(
    page: str, key: str, then: type
) -> None:
    """K3: a page is on top a moment before its parts are there. A key that came in
    that moment reached it, and onex ended with "No nodes match '#dnote' on
    DelegationScreen()" (K1 on a loaded computer, 2026-12-24)."""
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen(page))
        app.post_message(events.Key(key, None))
        await _until(app, pilot, lambda: isinstance(app.screen, then), 40.0)
        await _until(app, pilot, lambda: _settled(app), 10.0)
        assert isinstance(app.screen, then)


async def test_held_keys_let_go_too_early_go_back_in_the_order_they_were_typed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K3 for keys that were held already. The clock and the refresh can both let one go
    while Providers is not drawn: the first waits again, and before the others."""
    drawn = ProvidersScreen._pre_process
    ready = asyncio.Event()

    async def late(self: ProvidersScreen) -> bool:
        await ready.wait()
        return await drawn(self)

    async def busy() -> None:
        """An app that always has something to do does not stop to wait for the page,
        so the keys come before it is drawn."""
        await asyncio.sleep(0.005)
        if not ready.is_set():
            app.call_later(busy)

    monkeypatch.setattr(ProvidersScreen, "_pre_process", late)
    typed = [events.Key(_NAMED.get(c, c), c) for c in "\t\x1b/delegation\r"]
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen("config"))
        app._held_keys = list(typed)
        app._release_next()
        app._release_next()
        app.call_later(busy)
        for _ in range(30):
            await asyncio.sleep(0.01)
        waiting = [key.key for key in (*app._replays, *(app._held_keys or ()))]
        ready.set()
        await _until(app, pilot, lambda: isinstance(app.screen, DelegationScreen), 40.0)
        await _until(app, pilot, lambda: _settled(app), 10.0)
        assert waiting == [key.key for key in typed]
        assert isinstance(app.screen, DelegationScreen)


async def test_the_key_after_esc_does_not_need_the_page_that_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K2: the wait for the page to close was asked of that page itself. One that went
    first dropped it, and the command typed after Esc waited until the hold was over."""

    async def dropped(self: ModelPickScreen) -> None:
        """What a page does whose loop has ended."""

    monkeypatch.setattr(ModelPickScreen, "_invoke_and_clear_callbacks", dropped)
    assert isinstance(
        await _run("/model\r\x1b/delegation\r", DelegationScreen), DelegationScreen
    )


async def test_an_esc_that_only_clears_an_error_lets_the_next_key_go() -> None:
    """A held Esc that clears an error on screen closes nothing: the command typed
    after it waited until the hold was over."""
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.toast("That did not work.", "error")
        await _until(app, pilot, lambda: bool(app.screen.query(Toast)), 10.0)
        app._held_keys = [events.Key(_NAMED.get(c, c), c) for c in "\x1b/delegation\r"]
        app._release_next()
        await _until(app, pilot, lambda: isinstance(app.screen, DelegationScreen), 20.0)
        await _until(app, pilot, lambda: _settled(app), 10.0)
        assert isinstance(app.screen, DelegationScreen)


@pytest.mark.parametrize(
    ("typed", "then"),
    [
        (("r", "tab"), ProvidersScreen),
        (("k", "tab"), ProvidersScreen),
        (("r", "shift+tab"), DashboardScreen),
    ],
)
async def test_a_key_is_never_for_the_page_after_its_own(
    typed: tuple[str, ...], then: type
) -> None:
    """K5: typed on Docker, "r" and "k" are keys of the next page too."""
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen("docker"))
        await _until(app, pilot, lambda: _settled(app), 20.0)
        for key in typed:
            app.post_message(events.Key(key, key if len(key) == 1 else None))
        await _until(app, pilot, lambda: isinstance(app.screen, then), 20.0)
        for _ in range(12):
            await pilot.pause(0.01)
        await _until(app, pilot, lambda: _settled(app), 10.0)
        assert isinstance(app.screen, then)


async def test_a_letter_typed_right_after_esc_is_for_the_prompt() -> None:
    """K5 the other way round: Esc was typed first and has closed the page, so the
    letter still on its way through that page is for the prompt. It was lost."""
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen("docker"))
        await _until(app, pilot, lambda: _settled(app), 20.0)
        prompt = app.screen_stack[0].query_one("#prompt", Input)
        _burst(app, "\x1babc")
        await _until(app, pilot, lambda: prompt.value == "abc", 10.0)
        assert prompt.value == "abc"


async def test_a_key_typed_right_after_one_that_opens_a_window_is_for_the_window() -> (
    None
):
    """K5: "?" opens the keys and Esc closes them again, however fast they come."""
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen("config"))
        await _until(app, pilot, lambda: _settled(app), 20.0)
        page = app.screen
        opened: list[Screen[Any]] = []
        app.screen_change_signal.subscribe(page, opened.append, immediate=True)
        app.post_message(events.Key("question_mark", "?"))
        app.post_message(events.Key("escape", None))
        await _until(
            app,
            pilot,
            lambda: bool(opened) and app.screen is page and _settled(app),
            10.0,
        )
        assert [type(screen) for screen in opened] == [KeysScreen, ProvidersScreen]
        assert app.screen is page


async def test_an_esc_typed_behind_held_keys_waits_its_turn() -> None:
    """An error on screen let an Esc go ahead of the keys typed before it."""
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.toast("That did not work.", "error")
        await _until(app, pilot, lambda: bool(app.screen.query(Toast)), 10.0)
        app._at_work = events.Key("b", "b")
        app.post_message(events.Key("a", "a"))
        app.post_message(events.Key("escape", None))
        await _until(app, pilot, lambda: len(app._held_keys or ()) == 2, 2.0)
        assert [key.key for key in app._held_keys or ()] == ["a", "escape"]
        app._at_work = None
        app._release_next()
        await _until(app, pilot, lambda: app._held_keys is None, 10.0)
        assert not app._toasts.dismiss_errors()


@pytest.mark.parametrize(
    ("page", "keys", "pages", "line"),
    [
        # A key that acts at once (F2, Ctrl+T, Tab) went ahead of Esc, which was lost.
        ("config", "question_mark escape f2", [ProvidersScreen], ""),
        ("model", "tab escape a ctrl+t", [], "a"),
        # Tab does nothing in the window that "?" opens.
        ("config", "question_mark tab", [ProvidersScreen, KeysScreen], ""),
        # The page that was closing took the letters.
        ("config", "escape a b", [], "ab"),
        # What Ctrl+P, Esc in its menu and Enter open came after the next key.
        ("delegation", "slash ctrl+p f2 t", [], "/t"),
        ("dashboard", "ctrl+p r r", [], "/rr"),
        ("docker", "ctrl+p tab", [], "/config "),
        ("config", "ctrl+p escape question_mark", [ProvidersScreen, KeysScreen], ""),
        ("settings", "enter escape", [], ""),
        # On an empty line "?" is no letter: it opens the keys, or closes them.
        ("main", "question_mark question_mark", [], ""),
        ("docker", "escape question_mark r", [KeysScreen], ""),
        # Enter acts at once here too, and what it chooses comes after it: the "/" was
        # lost, and the rest of the command ran as a task.
        ("sign-in", "down enter slash h", [], "/h"),
        # On a page a letter does something: the next one is for what that opened.
        ("config", "k a b", [ProvidersScreen, KeyScreen], "ab"),
    ],
)
async def test_keys_typed_at_once_do_what_they_do_one_after_another(
    monkeypatch: pytest.MonkeyPatch,
    page: str,
    keys: str,
    pages: list[type],
    line: str,
) -> None:
    """K7."""
    monkeypatch.setattr(cli_tui, "choose_local_only", lambda: None)
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        if page in ("settings", "sign-in"):
            app.push_screen(SettingsScreen() if page == "settings" else SignInScreen())
        elif page != "main":
            app.push_screen(await app.tab_screen(page))
        await _until(app, pilot, lambda: _settled(app), 20.0)
        for key in keys.split():
            char = _CHARS.get(key, key if len(key) == 1 else None)
            app.post_message(events.Key(key, char))
        quiet = 0
        while app._running and quiet < 15:
            await pilot.pause(0.01)
            busy = app._at_work or app._held_keys or app._replays or app.tab_pending
            quiet = 0 if busy or not _settled(app) else quiet + 1
        assert [type(screen) for screen in app.screen_stack[1:]] == pages
        prompt = app.screen_stack[0].query_one("#prompt", Input)
        typed = app.focused if isinstance(app.focused, Input) else prompt
        assert typed.value == line


async def test_quick_tabs_pass_over_the_pages_between() -> None:
    """K7: the keys after a Tab wait for its page, but one more Tab does not: four in
    one go open the fourth page, not one page after another."""
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen("config"))
        await _until(app, pilot, lambda: _settled(app), 20.0)
        opened: list[Screen[Any]] = []
        app.screen_change_signal.subscribe(
            app.screen_stack[0], opened.append, immediate=True
        )
        for _ in range(4):
            app.post_message(events.Key("tab", None))
        await _until(app, pilot, lambda: isinstance(app.screen, DockerScreen), 20.0)
        await _until(app, pilot, lambda: _settled(app), 10.0)
        assert isinstance(app.screen, DockerScreen)
        assert len(opened) < 4


async def test_a_tab_passed_over_leaves_no_line_on_the_terminal() -> None:
    """K7: the second Tab calls off the page of the first before its work has begun.
    Python then wrote "coroutine 'OnexTui.switch_tab' was never awaited"."""
    with warnings.catch_warnings(record=True) as said:
        warnings.simplefilter("always")
        await _run("/model\r\t\t", DashboardScreen)
        gc.collect()
    assert [w for w in said if "never awaited" in str(w.message)] == []


async def test_a_task_is_made_in_its_first_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K9: until then there is nothing that Python could call "never awaited"."""
    made: list[str] = []

    def noted(name: str) -> None:
        real = getattr(OnexTui, name)

        def make(self: OnexTui, *args: Any) -> Any:
            made.append(name)
            return real(self, *args)

        monkeypatch.setattr(OnexTui, name, make)

    noted("_guarded")
    noted("_delegate")
    # A worker takes a function only when it is an async one.
    monkeypatch.setattr(OnexTui, "_guarded", markcoroutinefunction(OnexTui._guarded))
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        await app._run_prompt("explain app.py")
        assert app.busy()
        assert not app._task_begun
        assert made == []
        await _until(app, pilot, lambda: made == ["_guarded", "_delegate"], 10.0)
        await _until(app, pilot, lambda: not app.busy(), 10.0)


async def test_letters_do_not_wait_for_what_onex_does_with_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K7: onex looks through its commands after each letter. Letters that waited for
    that came late: 300 at once took 12 seconds, 40 ms each."""
    seen: list[str] = []
    each = 0.2

    async def slow(self: OnexTui, event: Input.Changed) -> None:
        await asyncio.sleep(each)
        seen.append(event.value)

    monkeypatch.setattr(OnexTui, "on_input_changed", slow)
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        prompt = app.query_one("#prompt", Input)
        _burst(app, "abcdefgh")
        while prompt.value != "abcdefgh" and len(seen) < 8:
            await asyncio.sleep(0.001)
        done, each = len(seen), 0.0
        await _until(app, pilot, lambda: len(seen) == 8, 20.0)
        assert prompt.value == "abcdefgh"
        assert done < 2


async def test_an_arrow_held_down_does_not_wait_for_the_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K7: each row shows its details. The mark goes on to where the arrow was let go,
    and does not run after it row by row."""
    shown: list[int] = []
    each = 0.0

    async def slow(self: OnexTui, event: DataTable.RowHighlighted) -> None:
        await asyncio.sleep(each)
        shown.append(event.cursor_row)

    monkeypatch.setattr(OnexTui, "on_data_table_row_highlighted", slow, raising=False)
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen("config"))
        await _until(app, pilot, lambda: _settled(app), 20.0)
        table = app.screen.query_one("#providers", DataTable)
        await _until(app, pilot, lambda: app.focused is table, 10.0)
        for _ in range(30):
            await pilot.pause(0.01)
        shown.clear()
        each, last = 0.2, table.row_count - 1
        for _ in range(last):
            app.post_message(events.Key("down", None))
        while table.cursor_row != last and len(shown) < 5:
            await asyncio.sleep(0.001)
        done, each = len(shown), 0.0
        await _until(app, pilot, lambda: last in shown, 20.0)
        assert table.cursor_row == last
        assert done < 2


async def test_an_arrow_waits_for_another_key_as_every_key_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K7: only the same key again is one that is held down."""
    let_go = asyncio.Event()

    async def stuck(self: DockerScreen, event: events.Key) -> None:
        await let_go.wait()

    monkeypatch.setattr(DockerScreen, "on_key", stuck, raising=False)
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen("docker"))
        await _until(app, pilot, lambda: _settled(app), 20.0)
        for key in ("down", "down", "up", "up"):
            app.post_message(events.Key(key, None))
        for _ in range(500):  # a pause of the pilot would wait for the stuck page
            await asyncio.sleep(0.01)
            if len(app._held_keys or ()) == 2:
                break
        waiting = [key.key for key in app._held_keys or ()]
        let_go.set()
        await _until(app, pilot, lambda: app._held_keys is None, 10.0)
        assert waiting == ["up", "up"]


async def test_a_page_that_takes_too_long_keeps_no_key_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K7: a key waits one second at most. Then it goes ahead of the one before it,
    and that one is not for the page that this one opened (K5)."""
    monkeypatch.setattr(cli_tui, "_HOLD_SECONDS", 0.2)
    let_go = asyncio.Event()
    ran: list[str] = []

    async def stuck(self: DockerScreen, event: events.Key) -> None:
        await let_go.wait()

    monkeypatch.setattr(DockerScreen, "on_key", stuck, raising=False)
    monkeypatch.setattr(
        ProvidersScreen, "action_refresh", lambda _: ran.append("refresh")
    )
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen("docker"))
        await _until(app, pilot, lambda: _settled(app), 20.0)
        app.post_message(events.Key("r", "r"))
        app.post_message(events.Key("tab", None))
        for _ in range(500):  # a pause of the pilot would wait for the stuck page
            await asyncio.sleep(0.01)
            if isinstance(app.screen, ProvidersScreen):
                break
        went_ahead = isinstance(app.screen, ProvidersScreen)
        let_go.set()
        await _until(app, pilot, lambda: _settled(app), 10.0)
        for _ in range(12):
            await pilot.pause(0.01)
        assert went_ahead
        assert ran == []


@pytest.mark.parametrize("before", ["", "xxx"])
async def test_ctrl_c_waits_for_no_page(
    monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    """K7: the keys typed while a page is being read are for that page. Ctrl+C is for
    onex: it quits at once, however many keys wait for the page."""
    app = _app()
    reading = asyncio.Event()

    async def for_ever(name: str) -> Screen[object]:
        reading.set()
        await asyncio.Event().wait()
        raise AssertionError(name)

    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen("docker"))
        await _until(app, pilot, lambda: _settled(app), 20.0)
        monkeypatch.setattr(app, "tab_screen", for_ever)
        app.post_message(events.Key("tab", None))
        await asyncio.wait_for(reading.wait(), 10.0)
        _burst(app, before)
        app.post_message(events.Key("ctrl+c", None))
        await _until(app, pilot, lambda: not app._running or app._exit, 5.0)
        assert app._exit


async def test_ctrl_c_waits_once_for_a_page_that_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K7: every key before Ctrl+C had a time limit of its own, so ten of them kept it
    ten seconds. The keys that still wait then are dropped, as a terminal does: the
    Enter among them never answers the question that Ctrl+C asks."""
    monkeypatch.setattr(cli_tui, "_HOLD_SECONDS", 0.5)
    let_go = asyncio.Event()
    sent: list[str] = []
    send = OnexTui._send_key

    async def stuck(self: DockerScreen, event: events.Key) -> None:
        await let_go.wait()

    async def seen(self: OnexTui, event: events.Key) -> None:
        sent.append(event.key)
        await send(self, event)

    monkeypatch.setattr(DockerScreen, "on_key", stuck, raising=False)
    monkeypatch.setattr(OnexTui, "_send_key", seen)
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        page = await app.tab_screen("docker")
        app.push_screen(page)
        await _until(app, pilot, lambda: _settled(app), 20.0)
        monkeypatch.setattr(page, "_busy", True, raising=False)
        for key in ("r", *"xxxxx", "enter", "ctrl+c"):
            app.post_message(events.Key(key, key if len(key) == 1 else None))
        for _ in range(1000):  # a pause of the pilot would wait for the stuck page
            await asyncio.sleep(0.01)
            if "ctrl+c" in sent:
                break
        let_go.set()
        await _until(app, pilot, lambda: app.screen.is_mounted, 10.0)
        for _ in range(12):
            await pilot.pause(0.01)
        assert sent[-1] == "ctrl+c"
        assert len(sent) <= 3
        assert isinstance(app.screen, QuitWhileBusyScreen)


class _Clock:
    """The time that onex reads, moved by the test."""

    def __init__(self) -> None:
        self.now = time.monotonic()

    def monotonic(self) -> float:
        return self.now

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


async def test_ctrl_c_waits_no_second_time_after_the_key_before_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K7: the key before Ctrl+C ran out of time a moment before it did, was sent, and
    Ctrl+C then waited for that one as well: two seconds in all. A second Ctrl+C still
    waits for what the first one does."""
    clock, limit = _Clock(), 1.0
    monkeypatch.setattr(cli_tui, "_HOLD_SECONDS", limit)
    monkeypatch.setattr(tui_app, "time", clock)
    let_go = asyncio.Event()
    sent: list[str] = []
    send = OnexTui._send_key

    async def stuck(self: DockerScreen, event: events.Key) -> None:
        await let_go.wait()

    async def seen(self: OnexTui, event: events.Key) -> None:
        sent.append(event.key)
        await send(self, event)

    async def until(reached: Callable[[], bool]) -> bool:
        for _ in range(500):  # a pause of the pilot would wait for the stuck page
            if reached():
                return True
            await asyncio.sleep(0.01)
        return False

    monkeypatch.setattr(DockerScreen, "on_key", stuck, raising=False)
    monkeypatch.setattr(OnexTui, "_send_key", seen)
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        page = await app.tab_screen("docker")
        app.push_screen(page)
        await _until(app, pilot, lambda: _settled(app), 20.0)
        monkeypatch.setattr(page, "_busy", True, raising=False)
        app.post_message(events.Key("r", "r"))
        app.post_message(events.Key("x", "x"))
        assert await until(lambda: len(app._held_keys or ()) == 1)
        clock.now += limit / 4
        for _ in range(2):
            app.post_message(events.Key("ctrl+c", None))
        assert await until(lambda: len(app._held_keys or ()) == 3)
        clock.now += limit * 0.8  # now "x" has waited its second, and Ctrl+C has not
        went = await until(lambda: "x" in sent)
        clock.now += limit / 4  # and now it has
        stopped = await until(lambda: "ctrl+c" in sent)
        await asyncio.sleep(0.1)
        by_then = [*sent]
        let_go.set()
        clock.now += limit * 10  # whatever still waits goes
        await _until(app, pilot, lambda: not app._held_keys, 10.0)
        assert (went, stopped) == (True, True)
        assert by_then == ["r", "x", "ctrl+c"]


@pytest.mark.parametrize("page", ["config", "model", "delegation", "dashboard"])
async def test_a_read_that_lands_as_its_page_goes_draws_nothing(page: str) -> None:
    """K8: quitting takes the pages down while a read of the usage may still run."""
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen(page))
        await _until(app, pilot, lambda: _settled(app), 20.0)
        going: Any = app.screen
        closing = app.pop_screen()
        landed = 0
        while going in app._registry:
            going.usage_read()
            landed += 1
            await asyncio.sleep(0)
        await closing
        assert landed > 1


@pytest.mark.parametrize(
    "page", ["config", "model", "delegation", "dashboard", "docker", "themes", "resume"]
)
async def test_a_page_that_was_left_draws_nothing_more(page: str) -> None:
    """K6: Textual hands a call that waits for the refresh to the page that is open
    then. A page's own parts are gone by that time."""
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen(page))
        await _until(app, pilot, lambda: _settled(app), 20.0)
        left = app.screen
        drawn: list[str] = []
        left.call_after_refresh(drawn.append, "open")
        await _until(app, pilot, lambda: bool(drawn), 10.0)
        app.push_screen(KeysScreen())
        left.call_after_refresh(drawn.append, "under a window")
        await _until(app, pilot, lambda: len(drawn) == 2, 10.0)
        await app.pop_screen()
        closing = app.pop_screen()
        left.call_after_refresh(drawn.append, "gone")
        await closing
        await _until(app, pilot, lambda: _settled(app), 10.0)
        for _ in range(6):
            await pilot.pause()
        assert drawn == ["open", "under a window"]


@pytest.mark.parametrize(
    "change", [lambda app: app.switch_tab("model"), OnexTui.open_add_models]
)
async def test_a_page_change_cut_off_by_the_next_one_does_not_end_onex(
    change: Callable[[OnexTui], Awaitable[None]],
) -> None:
    """K4: the next page's worker cancels the one before it. Cut off inside the
    change, the change stopped half way; the app waits for it as well, so onex was
    gone without a word, and the page that was left stayed in memory."""
    app = _app()
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        app.push_screen(await app.tab_screen("config"))
        await _until(app, pilot, lambda: app.screen.is_mounted, 20.0)
        first = app.screen
        app.run_worker(change(app), exclusive=True, group="tabs")
        while app.screen is first:  # until the change has begun
            await asyncio.sleep(0)
        app.run_worker(app.switch_tab("delegation"), exclusive=True, group="tabs")
        await _until(
            app,
            pilot,
            lambda: isinstance(app.screen, DelegationScreen) and _settled(app),
            20.0,
        )
        assert app._running
        assert isinstance(app.screen, DelegationScreen)
        assert _settled(app)


@pytest.mark.parametrize("short", [False, True])
async def test_fit_week_before_by_model_is_mounted(short: bool) -> None:
    """K2 on a loaded runner: a layout pass reached the dashboard after the
    board and the 7-day panel had mounted and before By model had; the
    fit read `#by-model` unguarded and raised NoMatches (Tests (Split 16/20),
    2026-12-09). A panel not yet mounted is a pass with nothing to fit."""
    app = OnexTui(
        root=_root,
        runner=_Runner([], by_command=_selected_rows(connection=False)),
        load_status=_status,
    )
    async with app.run_test(size=(120, 36)) as pilot:
        for _ in range(6):
            await pilot.pause()
        _burst(app, "/dashboard\r")
        for _ in range(100):
            await pilot.pause(0.01)
            if isinstance(app.screen, DashboardScreen):
                break
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        for _ in range(20):
            await pilot.pause(0.01)
        screen.set_class(short, "-short")
        real_query, real_query_one = screen.query, screen.query_one

        def query(selector: str | None = None) -> object:
            return real_query("#not-mounted" if selector == "#by-model" else selector)

        def query_one(selector: str, *args: Any) -> object:
            if selector == "#by-model":
                raise NoMatches(f"No nodes match {selector!r}")
            return real_query_one(selector, *args)

        # Board and week panel mounted, By model not yet: the state the layout
        # pass met on the loaded runner.
        patched: Any = screen
        patched.query = query
        patched.query_one = query_one
        try:
            screen._fit_week()
        finally:
            del patched.query, patched.query_one
