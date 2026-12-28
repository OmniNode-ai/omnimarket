# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sign-in screen that onex opens on while nobody is signed in (OMN-25070).

Failure modes, listed before the code:
  G1 signed out, a task, a command or a shortcut key gets past the screen
  G2 a failed or cancelled sign-in, or one that stored nothing, gets through
  G3 a saved or slow status read shows the open prompt to a signed-out person
  G4 /logout leaves onex open
  G5 Exit or Ctrl+C does not leave
  G6 at 80x24 a choice is cut off
  G7 a signed-in person is stopped
  G8 the link or the code is not shown, or a second sign-in starts beside it
  G9 opening onex, or a sign-out, starts a sign-in and a browser by itself
  G10 /login while signed in starts another sign-in
  G15 the pointer is missing, or not on the choice Enter takes
  G11 the raw `$ onex login` line is shown
  G30 Esc in the first instant of a sign-in or a task: the window closes and the sign-in
      runs on behind it, or onex stays busy until it is started again (OMN-26620)
  G31 a command and its Enter arrive at the same moment: Enter acts first and starts a
      sign-in (OMN-26620)
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import re
from collections.abc import Callable
from functools import partial
from typing import Any, cast

import pytest
from click import ClickException
from omnibase_core.cli.cli_commands import cli
from textual import events
from textual.pilot import Pilot
from textual.widgets import Input, OptionList

from omnimarket.nodes.node_onex_setup_effect import cli_dashboard, cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiStatus,
    OnexTui,
    SignedInScreen,
    SignInScreen,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in_cli
from tests.unit.nodes.node_onex_setup_effect.dplus_support import choose, mark
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _log_text

pytestmark = pytest.mark.unit

EMAIL = "person@example.test"
LOGIN = ("login", "--code")
LINK = "https://auth.example.test/device?user_code=WDJB-MJHT"


class _Disk:
    email: str | None = None
    name: str | None = None


class _Onex:
    """Stands in for the onex program: records calls, then does what it is told."""

    def __init__(self, disk: _Disk, code: int = 0, stores: str | None = EMAIL) -> None:
        self.disk, self.code, self.stores = disk, code, stores
        self.calls: list[tuple[str, ...]] = []
        self.hang = False

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        self.calls.append(argv)
        if argv[0] == "login":
            emit(
                "If the link does not open automatically, please visit "
                f"{LINK} and enter code WDJB-MJHT to complete sign-in."
            )
            emit("Waiting for sign-in to complete...")
        if self.hang:
            await asyncio.Event().wait()
        if argv[0] == "logout":
            self.disk.email = None
        elif self.stores and not self.code:
            self.disk.email = self.stores
        return self.code

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        # The app reads the models by itself at start; a user's task is a delegate.
        if argv[0] != "models" and argv[0] != "dashboard":
            self.calls.append(argv)
        return 0, "{}", ""

    def in_terminal(self, argv: tuple[str, ...]) -> int:
        self.calls.append(argv)
        return 0


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> _Disk:
    held = _Disk()
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: held.email)
    monkeypatch.setattr(cli_tui, "signed_in_name", lambda: held.name, raising=False)
    return held


def _app(onex: _Onex, *, slow: bool = False) -> OnexTui:
    async def status() -> ModelTuiStatus:
        if slow:
            await asyncio.Event().wait()
        email = onex.disk.email
        return ModelTuiStatus(
            model="m",
            models=1,
            delegation="off",
            signed_in=email is not None,
            account=email,
        )

    return OnexTui(root=cli, runner=onex, load_status=status)


def _said(app: OnexTui) -> str:
    return str(app.screen.query_one("#gate-said").render())


async def _choose(pilot: Pilot[int], app: OnexTui, way: str) -> None:
    await choose(pilot, app, way)
    await pilot.pause(0.3)


@pytest.mark.parametrize(
    "keys",
    [
        ("h", "i"),
        ("slash", "c", "o", "n", "f", "i", "g"),
        ("ctrl+p",),
        ("1",),
        ("tab",),
        ("question_mark",),
    ],
)
async def test_g1_no_key_gets_past(disk: _Disk, keys: tuple[str, ...]) -> None:
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.2)
        await pilot.press(*keys)
        await pilot.pause(0.2)
        assert isinstance(app.screen, SignInScreen)
        assert app.screen_stack[0].query_one("#prompt", Input).value == ""
        assert onex.calls == []


async def test_g1_a_submitted_task_runs_nothing(disk: _Disk) -> None:
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        await app._palette_run("write a poem")
        await pilot.pause(0.2)
        assert onex.calls == []


@pytest.mark.parametrize("code", [1, 0])
async def test_g2_a_sign_in_that_stored_nothing_stays(disk: _Disk, code: int) -> None:
    app = _app(_Onex(disk, code, None))
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        await _choose(pilot, app, "sign-in")
        assert isinstance(app.screen, SignInScreen)
        assert "The sign-in did not finish. Choose “With OmniNode”" in _said(app)
        assert app.screen.query_one("#gate-choices", OptionList).display


async def test_g2_g8_cancel_stays_and_the_code_is_shown(disk: _Disk) -> None:
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        await _choose(pilot, app, "sign-in")
        assert LINK in _said(app)
        assert "enter code WDJB-MJHT" in _said(app)
        assert "Waiting" in _said(app)
        await pilot.press("enter")
        assert onex.calls == [LOGIN]
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert isinstance(app.screen, SignInScreen)
        assert "Sign-in cancelled. Choose “With OmniNode” to try again." in _said(app)


async def test_g3_a_slow_read_and_an_old_saved_state_stay_closed(disk: _Disk) -> None:
    cli_tui.StatusStore.save(
        ModelTuiStatus(model="m", models=1, signed_in=True, account=EMAIL)
    )
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex, slow=True)
    app._status = ModelTuiStatus(model="m", models=1, signed_in=True, account=EMAIL)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, SignInScreen)


async def test_g4_g7_g9_it_signs_in_once_and_logout_waits_for_enter(
    disk: _Disk,
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.5)
        assert onex.calls == []
        assert tui_design().words["gate_please"] in _said(app)
        await _choose(pilot, app, "sign-in")
        assert onex.calls == [LOGIN]
        assert not app.gated()
        await app._shortcut("logout")
        await pilot.pause(0.5)
        assert isinstance(app.screen, SignInScreen)
        assert onex.calls == [LOGIN, ("logout",)]
        await _choose(pilot, app, "sign-in")
        assert onex.calls == [LOGIN, ("logout",), LOGIN]
        assert not app.gated()


def _lines(app: OnexTui) -> str:
    return _log_text(app)


@pytest.mark.parametrize("command", ["login", "logout"])
async def test_g10_g11_no_second_sign_in_and_no_raw_command_line(
    disk: _Disk, command: str
) -> None:
    disk.email = EMAIL
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.4)
        await app._shortcut(command)
        await pilot.pause(0.4)
        assert "$ onex" not in _lines(app)
        if command == "login":
            assert onex.calls == []
            assert isinstance(app.screen, SignedInScreen)
            assert EMAIL in str(app.screen.query_one("#si-account").render())
        else:
            assert onex.calls == [("logout",)]


async def test_g16_logout_shows_the_sign_in_and_none_of_its_own_output(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk.email = EMAIL
    onex = _Onex(disk)
    plain = onex.stream

    async def stream(argv: Any, emit: Any, stdin: Any = None) -> int:
        emit("Signed out of dev (someone).")
        return await plain(argv, emit, stdin)

    monkeypatch.setattr(onex, "stream", stream)
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.4)
        await app._shortcut("logout")
        await pilot.pause(0.4)
        assert isinstance(app.screen, SignInScreen)
        assert "Signed out" not in _lines(app)
        assert "Signed out" not in _said(app)


async def test_g17_a_logout_that_fails_gives_a_next_step(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk.email = EMAIL
    onex = _Onex(disk)

    async def stream(argv: Any, emit: Any, stdin: Any = None) -> int:
        emit("The sign-in could not be removed.")
        return 1

    monkeypatch.setattr(onex, "stream", stream)
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.4)
        await app._shortcut("logout")
        await pilot.pause(0.4)
        assert "Try /logout again" in _lines(app)
        assert "could not be removed" not in _lines(app)


async def test_g7_a_signed_in_person_starts_at_the_prompt(disk: _Disk) -> None:
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert not app.gated()
        assert app.focused is not None
        assert app.focused.id == "prompt"


async def test_g5_continue_without_signing_in_opens_onex_and_is_remembered(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OMN-27629 (ruling 2026-12-15): local work needs no account. The choice opens
    onex at once, runs no sign-in, and the next start does not ask again."""
    # onex's own rule from the start: with the one the shared setup forces on, onex's
    # look every three seconds puts the window back, and a slow computer sees that.
    monkeypatch.setattr(cli_tui, "sign_in_required", sign_in_cli.sign_in_required)
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, SignInScreen)
        await _choose(pilot, app, "local")
        for _ in range(600):  # a busy computer closes it a little later
            if not isinstance(app.screen, SignInScreen):
                break
            await pilot.pause(0.05)
        assert not isinstance(app.screen, SignInScreen)
        assert app.return_code is None
        assert not [c for c in onex.calls if c[:1] == ("login",)]
    assert sign_in_cli.local_only_chosen()
    assert not sign_in_cli.sign_in_required()
    again = _app(_Onex(disk))
    async with again.run_test() as pilot:
        await pilot.pause(0.3)
        assert not isinstance(again.screen, SignInScreen)


# OMN-27629: Quit is the third choice, after Continue without signing in.
@pytest.mark.parametrize("keys", [("down", "down", "enter"), ("ctrl+c",)])
async def test_g5_exit_and_ctrl_c_leave(disk: _Disk, keys: tuple[str, ...]) -> None:
    app = _app(_Onex(disk))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press(*keys)
        await pilot.pause(0.2)
        assert app.return_code == 0
        assert app._exit


async def test_g6_every_choice_and_the_code_fit_80x24(disk: _Disk) -> None:
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.3)
        box = app.screen.query_one("#gate-choices", OptionList)
        assert box.option_count == 3  # OMN-27629: Continue without signing in
        assert box.region.height >= 3
        assert box.region.bottom < 24
        await _choose(pilot, app, "sign-in")
        said = app.screen.query_one("#gate-said")
        assert "Waiting" in _said(app)
        assert said.region.height >= 3
        assert said.region.bottom <= 24


AGAIN = (*LOGIN, "--again")


@pytest.mark.parametrize("keys", [("escape",), ("down", "enter")])
async def test_g12_closing_the_signed_in_box_runs_nothing(
    disk: _Disk, keys: tuple[str, ...]
) -> None:
    disk.email = EMAIL
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.4)
        await app._shortcut("login")
        await pilot.pause(0.3)
        assert app.screen.query_one("#si-box").region.bottom <= 24
        await pilot.press(*keys)
        await pilot.pause(0.3)
        assert onex.calls == []
        assert app.screen is app.screen_stack[0]


@pytest.mark.parametrize("leave", [("escape", "escape"), ("escape", "down", "enter")])
async def test_g13_signing_in_again_then_cancelling_keeps_the_sign_in(
    disk: _Disk, leave: tuple[str, ...]
) -> None:
    disk.email = EMAIL
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.4)
        await app._shortcut("login")
        await pilot.pause(0.3)
        await _choose(pilot, app, "again")
        assert onex.calls == [AGAIN]
        assert LINK in _said(app)
        app.sync_gate()
        await pilot.pause(0.2)
        assert isinstance(app.screen, SignInScreen)
        for key in leave:
            await pilot.press(key)
            await pilot.pause(0.3)
        assert disk.email == EMAIL
        assert not app.gated()
        assert app.return_code is None


async def test_g14_signing_in_again_that_works_closes_the_screen(disk: _Disk) -> None:
    disk.email = EMAIL
    onex = _Onex(disk, stores="other@example.test")
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.4)
        await app._shortcut("login")
        await pilot.pause(0.3)
        await _choose(pilot, app, "again")
        await pilot.pause(0.5)
        assert onex.calls == [AGAIN]
        assert disk.email == "other@example.test"
        assert not app.gated()


def _rows(app: OnexTui, box: str) -> list[str]:
    return [str(o.prompt) for o in app.screen.query_one(box, OptionList).options]


async def test_g15_the_pointer_is_on_the_choice_enter_takes(disk: _Disk) -> None:
    app = _app(_Onex(disk))
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        # AC25 (D+) replaced the AC20 marker: the tinted row is the highlight.
        assert _rows(app, "#gate-choices") == [
            # OMN-26620 AC216: work on this computer comes first.
            "  On this computer   No account needed. Also works without internet.",
            "  With OmniNode      Sign in for cloud models and your dashboard.",
            "  Quit",
        ]
        assert app.screen.query_one("#gate-choices", OptionList).highlighted == 0
        await pilot.press("down")
        await pilot.pause(0.2)
        assert app.screen.query_one("#gate-choices", OptionList).highlighted == 1


async def test_g15_the_signed_in_box_points_the_same_way(disk: _Disk) -> None:
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test() as pilot:
        await pilot.pause(0.4)
        await app._shortcut("login")
        await pilot.pause(0.3)
        # AC25 (D+) replaced the AC20 marker.
        assert _rows(app, "#si-choices") == ["  Sign in again", "  Close"]
        assert app.screen.query_one("#si-choices", OptionList).highlighted == 0


# G18 a failure hides its reason; G19 a sign-out elsewhere is not noticed;
# G20 a tab that finishes loading takes the sign-in screen's place;
# G21 the name is blank until a slow read ends; G22 a busy app leaves no choices
async def test_g18_a_failure_gives_a_next_step_without_raw_output(disk: _Disk) -> None:
    onex = _Onex(disk, code=1, stores=None)
    real = onex.stream

    async def stream(
        argv: tuple[str, ...], emit: Callable[[str], None], stdin: str | None = None
    ) -> int:
        code = await real(argv, emit, stdin)
        emit("Traceback (most recent call last):")
        emit("Error: sign-in failed: the code [b]expired[/b].")
        return code

    vars(onex)["stream"] = stream
    app = _app(onex)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        await _choose(pilot, app, "sign-in")
        await app.workers.wait_for_complete()
        await pilot.pause()
        said = _said(app)
        assert "the code [b]expired[/b]." not in said
        assert "Choose “With OmniNode” to try again" in said
        assert "Traceback" not in said
        box = app.screen.query_one("#gate-choices")
        assert box.display
        assert box.region.bottom <= 24
        assert box.region.height == 5  # three choices in their frame (AC216)


async def test_g19_a_sign_out_in_another_window_shows_the_sign_in(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.05)
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await app.workers.wait_for_complete()
        assert not app.gated()
        disk.email = None
        for _ in range(600):  # a busy computer looks a little later
            if app.gated():
                break
            await pilot.pause(0.05)
        assert app.gated()


@pytest.mark.parametrize("read", [False, True])
async def test_g27_the_sign_in_is_checked_while_the_name_is_not_drawn(
    disk: _Disk, read: bool
) -> None:
    """G27: the timed check runs before the header is mounted or after it is gone."""
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await app.workers.wait_for_complete()
        await app._main().query_one("#who").remove()
        app._status_read = read
        app.sync_gate()
        disk.email = None
        app.sync_gate()
        await pilot.pause()
        assert app.gated()


async def test_g20_a_slow_tab_never_replaces_the_sign_in(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test(size=(100, 30)) as pilot:
        await app.workers.wait_for_complete()
        real = app.tab_screen

        async def slow(name: str) -> Any:
            screen = await real(name)
            disk.email = None
            app.sync_gate()
            await pilot.pause()
            return screen

        monkeypatch.setattr(app, "tab_screen", slow)
        await app.switch_tab("config")
        await pilot.pause()
        assert isinstance(app.screen, SignInScreen)


async def test_g21_the_name_shows_before_the_status_is_read(disk: _Disk) -> None:
    disk.email = EMAIL
    app = _app(_Onex(disk), slow=True)
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause()
        assert str(app.screen_stack[0].query_one("#who").render()) == "person"


@pytest.mark.parametrize(
    ("email", "shown"),
    [("@x.test", "@x.test"), ("[red]a[/red]@x.test", "[red]a[/red]")],
)
async def test_g21_an_odd_account_still_has_a_name(
    disk: _Disk, email: str, shown: str
) -> None:
    disk.email = email
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert str(app.screen_stack[0].query_one("#who").render()) == shown


async def test_g22_a_busy_app_still_shows_the_choices(disk: _Disk) -> None:
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test(size=(100, 30)) as pilot:
        await app.workers.wait_for_complete()
        waiting = asyncio.Event()
        app._start_task(waiting.wait)
        screen = SignInScreen(again=True)
        await app.push_screen(screen)
        await pilot.pause()
        await pilot.pause()
        assert screen.query_one("#gate-choices").display
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is not screen
        assert app.busy()
        waiting.set()


async def _free(app: OnexTui, pilot: Pilot[int]) -> bool:
    """Whether onex is free again within two seconds."""
    for _ in range(200):
        if not app.busy():
            return True
        await pilot.pause(0.01)
    return False


@pytest.mark.parametrize("way", ["cancel_task", "action_escape", "action_interrupt"])
async def test_g30_a_task_stopped_in_its_first_instant_leaves_onex_free(
    disk: _Disk, way: str
) -> None:
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test(size=(100, 30)) as pilot:
        await app.workers.wait_for_complete()
        app._start_task(partial(asyncio.sleep, 0))  # one that ends by itself, before it
        assert await _free(app, pilot)
        app._start_task(asyncio.Event().wait)
        getattr(app, way)()
        assert await _free(app, pilot)
        assert not app.screen.query_one("#activity").display
        assert "cancelled after" in _log_text(app)


async def test_g30_a_stop_that_comes_late_never_hits_the_next_task(
    disk: _Disk,
) -> None:
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test(size=(100, 30)) as pilot:
        await app.workers.wait_for_complete()
        app._start_task(partial(asyncio.sleep, 0))
        app.cancel_task()
        for _ in range(100):
            if app.busy():
                await asyncio.sleep(0)
        assert not app.busy()
        waiting = asyncio.Event()
        app._start_task(waiting.wait)
        await pilot.pause(0.1)
        assert app.busy()
        waiting.set()


@pytest.mark.parametrize("first", ["esc", "sign-in"])
async def test_g30_esc_as_the_window_opens_leaves_no_sign_in_behind_it(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """Esc and the start of the sign-in in the same instant, in either order."""
    disk.email = EMAIL
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    monkeypatch.setattr(SignInScreen, "call_after_refresh", lambda *_: True)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.workers.wait_for_complete()
        screen = SignInScreen(again=True)
        await app.push_screen(screen)
        both = [screen.action_cancel, screen._begin]
        for step in both if first == "esc" else reversed(both):
            step()
        await pilot.pause(0.05)
        assert await _free(app, pilot)
        if first == "esc":
            assert app.screen is not screen
            assert onex.calls == []
        else:
            assert app.screen is screen
            assert screen.query_one("#gate-choices").display


async def test_g30_enter_and_esc_typed_at_once_leave_the_choices(disk: _Disk) -> None:
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause(0.3)
        mark(app, "sign-in")
        for key in ("enter", "escape"):
            app.post_message(events.Key(key, None))
        await pilot.pause(0.05)
        assert await _free(app, pilot)
        assert app.screen.query_one("#gate-choices").display


async def test_g31_quit_and_its_enter_typed_at_once_leave_onex(disk: _Disk) -> None:
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause(0.3)
        for key in ("q", "u", "i", "t", "enter"):
            app.post_message(events.Key(key, key if len(key) == 1 else None))
        for _ in range(500):
            if app.return_code is not None or onex.calls:
                break
            await asyncio.sleep(0.02)
        assert onex.calls == []
        assert app.return_code == 0


# B1 a dashboard that opened is reported as failed; B3 a failure hides the address
OPENED = '{"opened": "https://dash.test/auth/login"}'
SAYS = "Error: No browser could be opened here. Open https://dash.test/ yourself."


class _Dash(_Onex):
    reply: tuple[int, str, str] = (0, OPENED, "")

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("dashboard", "open"):
            return self.reply
        return await super().capture(argv, stdin)


@pytest.mark.parametrize("way", ["action", "tab"])
@pytest.mark.parametrize("fails", [False, True])
async def test_b1_b3_open_reports_what_happened(
    disk: _Disk, way: str, fails: bool
) -> None:
    disk.email = EMAIL
    onex = _Dash(disk)
    if fails:
        onex.reply = (1, "", SAYS)
    app = _app(onex)
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()
        if way == "action":
            line = await app.dashboard_action("open")
        else:
            await app.switch_tab("dashboard")
            await pilot.pause()
            line = await cast(Any, app.screen)._act(app, "open")
        assert line is not None
        assert ("https://dash.test/ yourself" in str(line)) is fails
        assert ("Opened in your browser" in str(line)) is not fails


async def test_g21_the_name_shows_as_soon_as_the_sign_in_is_stored(disk: _Disk) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()

        async def never() -> ModelTuiStatus:
            await asyncio.Event().wait()
            raise AssertionError

        app._load_status = never
        await _choose(pilot, app, "sign-in")
        for _ in range(20):
            await pilot.pause(0.02)
        assert not app.gated()
        assert str(app.screen_stack[0].query_one("#who").render()) == "person"


# G23 the account's id is shown although a name is known, or the last person's name
# stays; G24 a long name covers the screen
@pytest.mark.parametrize("slow", [True, False])
async def test_g23_the_persons_name_is_shown_not_the_account(
    disk: _Disk, slow: bool
) -> None:
    disk.email, disk.name = EMAIL, "Person [b]Example[/b]"
    app = _app(_Onex(disk), slow=slow)
    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause(0.2)
        who = app.screen_stack[0].query_one("#who")
        assert str(who.render()) == "Person [b]Example[/b]"


async def test_g23_another_persons_name_replaces_the_last(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.05)
    disk.email, disk.name = EMAIL, "First Person"
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()
        disk.email, disk.name = "second@example.test", None
        await app._refresh_status()
        await pilot.pause(0.3)
        assert str(app.screen_stack[0].query_one("#who").render()) == "second"


async def test_g24_a_long_name_is_cut_to_fit(disk: _Disk) -> None:
    disk.email, disk.name = EMAIL, "A" * 200
    app = _app(_Onex(disk))
    async with app.run_test(size=(80, 24)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        who = app.screen_stack[0].query_one("#who")
        assert str(who.render()).endswith("\u2026")
        assert who.region.width <= 36


# G25 one unreadable moment shows the sign-in screen; G26 a reason carries terminal
# codes, or pushes the choices off a small screen
async def test_g25_one_unreadable_moment_does_not_show_the_sign_in(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 600)
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test(size=(100, 30)) as pilot:
        await app.workers.wait_for_complete()
        disk.email = None
        app._watch_gate()
        disk.email = EMAIL
        await pilot.pause(0.8)
        assert not app.gated()
        disk.email = None
        app._watch_gate()
        # the second look runs on a 0.5 s timer: wait for it by deadline, not by one
        # fixed sleep, so a loaded runner cannot beat the sleep
        for _ in range(60):
            await pilot.pause(0.25)
            if app.gated():
                break
        assert app.gated()


async def test_g26_a_long_or_coloured_reason_stays_plain_and_fits(disk: _Disk) -> None:
    onex = _Onex(disk, code=1, stores=None)
    real = onex.stream

    async def stream(
        argv: tuple[str, ...], emit: Callable[[str], None], stdin: str | None = None
    ) -> int:
        code = await real(argv, emit, stdin)
        emit("Error: " + "\x1b[31m" + "why " * 2000)
        return code

    vars(onex)["stream"] = stream
    app = _app(onex)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        await _choose(pilot, app, "sign-in")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "\x1b" not in _said(app)
        box = app.screen.query_one("#gate-choices")
        assert box.display
        assert box.region.bottom <= 24


# A1 a sign-out or sign-in says it is delegating, and draws the task's path
@pytest.mark.parametrize(
    ("command", "says"), [("logout", "Signing out"), ("login", "Signing in")]
)
async def test_a1_a_sign_out_never_says_delegating(
    disk: _Disk, command: str, says: str
) -> None:
    disk.email = EMAIL
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()
        app._start_task(
            partial(app._run_sign_in, command), verb=app._sign_in_verb(command)
        )
        await pilot.pause(0.3)
        line = str(app.screen_stack[0].query_one("#activity").render())
        assert says in line
        # A sign-in waits minutes and can be cancelled; a sign-out takes a moment
        # and reads like a test with a timer (operator 2026-12-01).
        # Amended 2026-12-06 (key audit 2, review): esc cancel, as everywhere.
        assert ("esc cancel" in line) is (command == "login")
        assert (re.search(r"\d+s", line) is not None) is (command == "login")
        for word in ("Starting", "Your task", "best model"):
            assert word not in line


async def test_a1_control_a_task_still_says_starting(disk: _Disk) -> None:
    """Amended 2026-12-23 (OMN-26620 AC197): a task shows its real step, and the first
    one is "Starting"; the made-up words, "Delegating" among them, are gone."""
    disk.email = EMAIL
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()
        app._start_task(asyncio.Event().wait, verb=app._sign_in_verb("logout"))
        app.cancel_task()
        await pilot.pause(0.3)
        app._start_task(asyncio.Event().wait)
        await pilot.pause(0.3)
        line = str(app.screen_stack[0].query_one("#activity").render())
        assert "Starting" in line
        assert "Your task" in line


async def test_a1_the_logout_command_uses_the_sign_out_words(disk: _Disk) -> None:
    disk.email = EMAIL
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()
        await app._sign_in_command("logout")
        await pilot.pause(0.3)
        line = str(app.screen_stack[0].query_one("#activity").render())
        assert "Signing out" in line


def test_g28_the_name_is_not_drawn_once_every_screen_is_gone() -> None:
    """G28: a sign-in that ends while onex is quitting raised IndexError."""
    app = OnexTui()
    assert not app.screen_stack
    app._draw_who()


async def test_g29_a_task_that_runs_while_onex_quits_leaves_no_error(
    disk: _Disk,
) -> None:
    """G29: its clocks ticked once more while the screens closed, and onex ended with an
    error on the terminal."""
    disk.email = EMAIL
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()
        await app._sign_in_command("logout")
        await pilot.pause()
    app._render_status()  # what the clocks call
    app._render_activity()


# -- The beta and the 0.0.2 release open the reference sign-in screen --
#
#   B1  an older onex install meets the new sign-in screen
#   B2  the beta or 0.0.2 opens without asking
#   B3  a signed-out person on 0.0.2 can open the dashboard
#   B4  signing out in an older install brings the sign-in screen up
#   B5  an unreadable version takes the gated path


def _installed(monkeypatch: pytest.MonkeyPatch, version: str | None) -> None:
    def found(name: str) -> str:
        if name != "omninode-onex" or version is None:
            raise importlib.metadata.PackageNotFoundError(name)
        return version

    monkeypatch.setattr(cli_tui, "sign_in_required", sign_in_cli.sign_in_required)
    monkeypatch.setattr(sign_in_cli.metadata, "version", found)


_VERSIONS = [
    ("0.0.1.dev1", True),
    ("0.0.2b1", True),
    ("0.0.2", True),
    ("0.0.1.post1", False),
    ("0.0.1", False),
    # A version that cannot be read asks for a sign-in: the rule fails closed (amendment 8).
    ("not a version", True),
    (None, True),
]


@pytest.mark.parametrize(("version", "asks"), _VERSIONS)
async def test_b1_b2_b5_the_beta_and_release_are_asked(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch, version: str | None, asks: bool
) -> None:
    _installed(monkeypatch, version)
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.gated() is asks


@pytest.mark.parametrize(("version", "asks"), _VERSIONS)
async def test_b3_the_dashboard_tab_is_shut_for_the_beta_and_release(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch, version: str | None, asks: bool
) -> None:
    disk.email = EMAIL
    _installed(monkeypatch, version)
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()
        disk.email = None
        app.show_account(None)
        assert app.signed_out() is True
        assert app.must_sign_in() is asks
        await pilot.pause()


def test_b3_the_release_dashboards_local_open_requires_sign_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_dashboard import (
        HandlerSetupDashboard,
    )

    _installed(monkeypatch, "0.0.2")
    monkeypatch.setattr(cli_dashboard, "signed_in_dashboard", lambda: None)

    def unexpected_open(_handler: HandlerSetupDashboard) -> None:
        pytest.fail("The dashboard was opened before sign-in")

    monkeypatch.setattr(HandlerSetupDashboard, "open_address", unexpected_open)
    with pytest.raises(ClickException, match="Run `onex login` first"):
        cli_dashboard._open_local(False)


@pytest.mark.parametrize("version", ["0.0.1.post1"])
async def test_b4_a_sign_out_without_the_beta_asks_nothing(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch, version: str | None
) -> None:
    disk.email = EMAIL
    _installed(monkeypatch, version)
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()
        await app._sign_in_command("logout")
        await app.workers.wait_for_complete()
        app._watch_gate()
        await pilot.pause(0.7)
        assert disk.email is None
        assert not app.gated()


async def test_b3_signed_out_without_the_beta_the_dashboard_tab_opens(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch, "0.0.1.post1")
    app = _app(_Onex(disk))
    async with app.run_test(size=(140, 44)) as pilot:
        await app.workers.wait_for_complete()
        await app._shortcut("dashboard")
        await pilot.pause()
        assert getattr(app.screen, "TAB", "") == "dashboard"
