# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629, from the operator's own test of the onex TUI on 2026-12-15.

Failure modes, each with the test that catches it:
  P1  /login at the prompt (signed out, local work chosen) shows only "Signing in…",
      never the browser link and code.
  P2  that sign-in, once it works, leaves its screen up or the app unsigned.
  P3  that sign-in fails and the screen offers Quit, or Close leaves onex.
  P4  Esc while it waits does not cancel, or a second Esc does not close.
  P5  /login while a task runs starts a second job.
  P6  Settings > Sign in offers Quit, which would leave onex from a Settings button.
  P7  the welcome tells a person who chose local work to sign in to start.
  P8  two in-process reads started together race in the lazy command loader and one
      fails (KeyError), so a fresh onex TUI says "could not read your setup".
  P9  the [DEV] label reaches a pipe that a program parses, or never reaches a person.
"""

from __future__ import annotations

import asyncio
import io
import threading
import time
from pathlib import Path
from typing import Any

import click
import pytest
from textual.widgets import Button, OptionList

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiStatus,
    SignInScreen,
)
from omnimarket.nodes.node_onex_setup_effect.cli_welcome_cards import next_step
from omnimarket.nodes.node_onex_setup_effect.handlers import handler_onex_command
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    HandlerOnexCommand,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in_cli
from omnimarket.nodes.node_onex_sign_in_effect import launcher
from omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_environment_label import (
    HandlerEnvironmentLabel,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_sign_in_gate_omn25070 import (
    EMAIL,
    LINK,
    _app,
    _Disk,
    _Onex,
    disk,
)

__all__ = ["disk"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@pytest.fixture
def local(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Signed out, and "Continue without signing in" chosen on this computer."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)


def _said(app: cli_tui.OnexTui) -> str:
    return str(app.screen.query_one("#gate-said").render())


def _choices(app: cli_tui.OnexTui) -> list[str]:
    box = app.screen.query_one("#gate-choices", OptionList)
    return [
        str(box.get_option_at_index(i).prompt).strip() for i in range(box.option_count)
    ]


async def test_p1_login_at_the_prompt_shows_the_link_and_code(
    disk: _Disk, local: None
) -> None:
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        assert not isinstance(app.screen, SignInScreen)
        await app._shortcut("login")
        await pilot.pause(0.4)
        assert isinstance(app.screen, SignInScreen)
        assert [c[0] for c in onex.calls].count("login") == 1
        shown = _said(app)
        assert LINK in shown, shown
        assert "WDJB-MJHT" in shown, shown


async def test_p2_a_finished_sign_in_closes_its_screen(
    disk: _Disk, local: None
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        await app._shortcut("login")
        await pilot.pause(0.6)
        assert disk.email == EMAIL
        assert not isinstance(app.screen, SignInScreen)
        assert app.return_code is None


async def test_p3_a_failed_sign_in_says_why_and_close_keeps_onex(
    disk: _Disk, local: None
) -> None:
    onex = _Onex(disk, code=1, stores=None)
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        await app._shortcut("login")
        await pilot.pause(0.6)
        assert isinstance(app.screen, SignInScreen)
        words = tui_design().words
        assert _choices(app) == [words["gate_sign_in_again"], words["gate_close"]]
        await pilot.press("down", "enter")
        await pilot.pause(0.3)
        assert not isinstance(app.screen, SignInScreen)
        assert app.return_code is None
        assert not app._exit


async def test_p4_esc_cancels_then_closes(disk: _Disk, local: None) -> None:
    onex = _Onex(disk)
    onex.hang = True
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        await app._shortcut("login")
        await pilot.pause(0.4)
        await pilot.press("escape")
        await pilot.pause(0.4)
        assert isinstance(app.screen, SignInScreen)
        assert "Sign-in cancelled. Choose “Sign in” to try again." in _said(app)
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert not isinstance(app.screen, SignInScreen)
        assert app.return_code is None
        assert not app._exit


async def test_p5_login_while_a_task_runs_starts_nothing(
    disk: _Disk, local: None
) -> None:
    onex = _Onex(disk)
    app = _app(onex)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        app._active_task = app.run_worker(asyncio.sleep(60))
        try:
            await app._shortcut("login")
            await pilot.pause(0.3)
            assert not isinstance(app.screen, SignInScreen)
            assert not [c for c in onex.calls if c[:1] == ("login",)]
        finally:
            app._active_task.cancel()
            app._active_task = None


async def test_p6_settings_sign_in_starts_at_once_with_close_not_quit(
    disk: _Disk, local: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        cli_tui,
        "settings_view",
        lambda _env, _say: {"account": None, "environment": "prod", "environments": []},
    )
    onex = _Onex(disk, code=1, stores=None)
    app = _app(onex)
    words = tui_design().words
    async with app.run_test(size=(120, 34)) as pilot:
        await pilot.pause(0.3)
        await app._shortcut("settings")
        await pilot.pause(0.6)
        button = next(
            b
            for b in app.screen.query(Button)
            if str(b.label) == words["settings_sign_in"]
        )
        button.press()
        await pilot.pause(0.6)
        assert isinstance(app.screen, SignInScreen)
        assert [c[0] for c in onex.calls].count("login") == 1
        assert words["gate_exit"] not in _choices(app)
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert app.return_code is None
        assert not app._exit


def _status(**kw: object) -> ModelTuiStatus:
    base: dict[str, Any] = {
        "model": None,
        "models": 0,
        "delegation": "off",
        "signed_in": False,
        "account": None,
    }
    base.update(kw)
    return ModelTuiStatus(**base)


def test_p7_welcome_asks_for_sign_in_only_while_it_is_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    words = tui_design().words
    set_up = _status(models=1, providers=1)
    monkeypatch.setattr(sign_in_cli, "sign_in_required", lambda: True)
    assert next_step(set_up).plain == words["next_signed_out"]
    # Nothing set up yet: the first setup step comes before the sign-in line.
    assert next_step(_status()).plain == words["next_none"]
    monkeypatch.setattr(sign_in_cli, "sign_in_required", lambda: False)
    assert next_step(set_up).plain != words["next_signed_out"]
    assert next_step(set_up).plain == words["next_models"]
    assert next_step(_status()).plain == words["next_none"]

    def broken() -> bool:
        raise RuntimeError("unreadable rule")

    monkeypatch.setattr(sign_in_cli, "sign_in_required", broken)
    assert next_step(set_up).plain == words["next_signed_out"]


class _RacyGroup(click.Group):
    """Loads its one command lazily the way omnibase_core does: look, load, delete.
    A pause between look and delete opens the window two threads meet in."""

    def __init__(self) -> None:
        super().__init__("onex")
        self._lazy = {"models": True}

    def get_command(self, ctx: click.Context, name: str) -> click.Command | None:
        found = super().get_command(ctx, name)
        if found is not None:
            return found
        if self._lazy.get(name):
            time.sleep(0.05)
            group = click.Group("models")

            @group.command("list")
            @click.option("--json", "as_json", is_flag=True)
            def _list(as_json: bool) -> None:
                click.echo('{"listed": true}')

            @group.command("connections")
            @click.option("--json", "as_json", is_flag=True)
            def _connections(as_json: bool) -> None:
                click.echo('{"status": "ready"}')

            self.add_command(group, name)
            del self._lazy[name]
            return group
        return None


async def test_p8_two_reads_started_together_both_succeed() -> None:
    for _ in range(3):  # each round a fresh, unloaded group
        runner = HandlerOnexCommand(root=_RacyGroup())
        listed: list[str] = []
        connected: list[str] = []
        codes = await asyncio.gather(
            runner.stream(("models", "list", "--json"), listed.append),
            runner.stream(("models", "connections", "--json"), connected.append),
        )
        assert codes == [0, 0], (listed, connected)
        assert listed == ['{"listed": true}']
        assert connected == ['{"status": "ready"}']


def test_p8_the_load_lock_is_not_held_while_a_command_runs() -> None:
    """Loading is one at a time; running is not: a slow command must not block."""
    started = threading.Event()
    release = threading.Event()
    root = click.Group("onex")

    @root.command("slow")
    def _slow() -> None:
        started.set()
        release.wait(5)

    out = io.StringIO()
    runner = HandlerOnexCommand(root=root)
    worker = threading.Thread(target=runner._invoke, args=(("slow",), out, out))
    worker.start()
    try:
        assert started.wait(5)
        assert handler_onex_command._LOAD_LOCK.acquire(timeout=1)
        handler_onex_command._LOAD_LOCK.release()
    finally:
        release.set()
        worker.join(5)


class _Tty(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.mark.parametrize(("tty", "shown"), [(True, True), (False, False)])
def test_p9_the_environment_label_is_for_a_person_only(
    monkeypatch: pytest.MonkeyPatch, tty: bool, shown: bool
) -> None:
    monkeypatch.delenv("ONEX_ENV", raising=False)
    err = _Tty(tty)
    monkeypatch.setattr("sys.stderr", err)
    rest = launcher._take_environment(
        ["--dev", "models", "list", "--json"], HandlerEnvironmentLabel()
    )
    assert rest == ["models", "list", "--json"]
    assert ("[DEV] onex is using dev." in err.getvalue()) is shown
    err2 = _Tty(True)
    monkeypatch.setattr("sys.stderr", err2)
    launcher._take_environment(["--prod", "cloud", "status"], HandlerEnvironmentLabel())
    assert err2.getvalue() == ""  # never on prod, even at a terminal
