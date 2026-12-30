# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/login, /logout and /settings in the onex TUI (OMN-25070 AC12, AC10).

Driven headless with Textual's run_test against the real ``onex`` command tree,
with a stub runner standing in for the CLI. Each command runs the CLI command of
the same name (``onex login``, ``onex logout``), and /settings calls the sign-in
node's ``settings_view``, so the TUI never signs anyone in by itself. Failure modes:

  S1  the three are missing from the / menu, or are listed out of order
      (/settings after /metering; /login and /logout after /theme, before /clear),
      or the list lives anywhere but tui_design.yaml.
  S2  /login or /logout does not run its CLI command, or runs something else.
  S3  /settings does not show the account, the environment with a switch, the
      dashboard address and the theme; it reads anything but the sign-in node's
      own ``settings_view`` (the function ``onex settings`` prints); the switch
      does not ask it for the new environment; the theme row does not open /theme.
  S4  the header does not show the signed-in email, or "Not signed in" when
      signed out.
  S6  Esc does not cancel a /login that waits for the browser, or a second one
      starts beside it.
  S7  /dashboard opens before the first status read lands, or after it failed,
      for a person who is signed out.
  S8  an operator `settings` command, or a login or settings typed with options,
      runs from the customer app.
  S9  a failed status read after a sign-out keeps showing the old account.
  S10 Tab cannot pass the dashboard while signed out, or a click on it leaves
      the tab bar on a tab that did not open.
  S5  /dashboard opens the dashboard while signed out instead of saying to run
      onex login first (OMN-26727 AC10, provided here).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest
from omnibase_core.cli.cli_commands import cli
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_theme import theme_label
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    DashboardScreen,
    ModelTuiStatus,
    OnexTui,
    SettingsScreen,
    ThemeScreen,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _log_text,
    _Runner,
    _type,
)

pytestmark = pytest.mark.unit

# Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
_CUSTOMER = [
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
    "/config",
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
    "/model",
    "/delegation",
    "/dashboard",
    "/docker",
    "/doctor",
    # AC48: /metering is no longer listed; it prints the numbers.
    "/resume",
    "/settings",
    # Amended 2026-12-24 (OMN-26620 AC220, AC226): /privacy after /settings, /feedback after /help.
    "/privacy",
    "/theme",
    # Amended 2026-12-08 (OMN-25070 amendment 6, AC33): /update after /theme.
    "/update",
    "/login",
    "/logout",
    "/clear",
    "/help",
    "/feedback",
    "/quit",
]

_EMAIL = "person@example.test"
_NAME = "person"


def _view(*, account: str | None, environment: str = "dev") -> dict[str, object]:
    return {
        "signed_in": account is not None,
        "account": account,
        "environment": environment,
        "dashboard": f"https://dashboard.{environment}.test",
        "gateway": f"https://gateway.{environment}.test",
        "environments": ["dev", "staging"],
    }


class _SettingsView:
    """Stands in for the sign-in node's settings_view; records what it was asked."""

    def __init__(self, account: str | None) -> None:
        self.account = account
        self.environment = "dev"
        self.asked: list[str | None] = []

    def __call__(
        self, environment: str | None, say: Callable[[str], None]
    ) -> dict[str, object]:
        self.asked.append(environment)
        if environment is not None and self.account is not None:
            say(f"Signed out of dev ({self.account}) first.")
            self.account = None
        self.environment = environment or self.environment
        return _view(account=self.account, environment=self.environment)


@pytest.fixture
def view(monkeypatch: pytest.MonkeyPatch) -> _SettingsView:
    """The Settings page, and the saved sign-in it reads: one file in real life, so a
    look at it never disagrees with the page (OMN-27629 AC13)."""
    fake = _SettingsView(_EMAIL)
    monkeypatch.setattr(cli_tui, "settings_view", fake)
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: fake.account)
    monkeypatch.setattr(cli_tui, "run_environment", lambda: (fake.environment, None))
    # Signed out after the switch, the person goes on without signing in.
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)
    return fake


class _Account:
    """A status loader whose account the test changes, as `onex login` would."""

    def __init__(self, account: str | None) -> None:
        self.account = account

    async def __call__(self) -> ModelTuiStatus:
        return ModelTuiStatus(
            model="Qwen3.8-27B",
            delegation="off",
            signed_in=self.account is not None,
            account=self.account,
        )


@pytest.fixture(autouse=True)
def _customer_view(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEX_CLI_SHOW_ALL_COMMANDS", raising=False)


def _app(runner: _Runner, status: _Account) -> OnexTui:
    return OnexTui(root=cli, runner=runner, load_status=status)


def _palette(app: OnexTui) -> list[str]:
    return [
        next(word for word in str(option.prompt).split() if word.startswith("/"))
        for option in app.query_one("#palette").options
    ]


def _header(app: OnexTui) -> str:
    return str(app.screen_stack[0].query_one("#header").render())


# -- S1 -----------------------------------------------------------------------


async def test_slash_lists_settings_login_and_logout_in_their_places() -> None:
    app = _app(_Runner([]), _Account(None))
    async with app.run_test() as pilot:
        await pilot.press("slash")
        assert _palette(app) == _CUSTOMER


def test_the_three_are_declared_in_tui_design_yaml() -> None:
    declared = ["/" + " ".join(path) for path in tui_design().customer_commands]
    assert declared == _CUSTOMER


# -- S2 -----------------------------------------------------------------------


@pytest.mark.parametrize("command", ["login", "logout"])
async def test_login_and_logout_run_the_cli_command_and_show_no_output(
    command: str,
) -> None:
    said = f"onex {command} said this"
    runner = _Runner([said])
    status = _Account(None if command == "login" else _EMAIL)
    app = _app(runner, status)
    async with app.run_test() as pilot:
        await pilot.pause()
        status.account = _EMAIL if command == "login" else None
        await _type(pilot, f"/{command}")
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        argv = ("login", "--code") if command == "login" else (command,)
        assert argv in runner.calls
        assert said not in _log_text(app)


# -- S3 -----------------------------------------------------------------------


async def test_settings_shows_account_environment_dashboard_and_theme(
    view: _SettingsView,
) -> None:
    app = _app(_Runner([]), _Account(_EMAIL))
    async with app.run_test() as pilot:
        await _type(pilot, "/settings")
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, SettingsScreen)
        shown = app.screen.shown_text()
        assert _EMAIL in shown
        assert "dev" in shown
        # Amended 2026-12-07 (OMN-26620, CodeQL py/incomplete-url-substring-sanitization):
        # the same whole-word check, written as a set so it reads as one.
        assert {"https://dashboard.dev.test"} <= set(shown.split())
        # Amended 2026-12-06 (OMN-26620, screen review R1-16)
        assert theme_label(app.theme) in shown
        assert view.asked == [None]


async def test_settings_shows_not_signed_in(view: _SettingsView) -> None:
    view.account = None
    app = _app(_Runner([]), _Account(None))
    async with app.run_test() as pilot:
        await _type(pilot, "/settings")
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert tui_design().words["header_signed_out"] in app.screen.shown_text()


async def test_the_environment_switch_signs_out_and_switches(
    view: _SettingsView,
) -> None:
    app = _app(_Runner([]), _Account(_EMAIL))
    async with app.run_test() as pilot:
        await _type(pilot, "/settings")
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        await pilot.click("#env-staging")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert view.asked == [None, "staging"]
        shown = app.screen.shown_text()
        assert "https://dashboard.staging.test" in shown.split()
        assert tui_design().words["header_signed_out"] in shown
        assert f"Signed out of dev ({_EMAIL}) first." in shown


async def test_the_theme_row_opens_the_theme_picker(view: _SettingsView) -> None:
    app = _app(_Runner([]), _Account(_EMAIL))
    async with app.run_test() as pilot:
        await _type(pilot, "/settings")
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        await pilot.click("#settings-theme")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, ThemeScreen)


# -- S4 -----------------------------------------------------------------------


def _who(app: OnexTui) -> str:
    return str(app.screen_stack[0].query_one("#who").render())


@pytest.mark.parametrize("size", [(140, 44), (80, 24)])
async def test_the_name_is_green_at_the_top_right_and_the_email_is_nowhere(
    size: tuple[int, int],
) -> None:
    app = _app(_Runner([]), _Account(_EMAIL))
    async with app.run_test(size=size) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        who = app.screen_stack[0].query_one("#who")
        assert who.region.y == 0
        assert size[0] - 3 <= who.region.right <= size[0]
        assert who.region.width < size[0] // 2
        assert str(app._who().style) == cli_tui._style("success")
        strips = app.screen._compositor.render_strips()
        rows = ["".join(seg.text for seg in row) for row in strips]
        assert _NAME in rows[0]
        assert not any(_EMAIL in row for row in rows)


async def test_the_header_shows_the_signed_in_name() -> None:
    app = _app(_Runner([]), _Account(_EMAIL))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert _NAME in _who(app)


async def test_the_header_says_not_signed_in() -> None:
    app = _app(_Runner([]), _Account(None))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert tui_design().words["header_signed_out"] in _who(app)


# -- S5 -----------------------------------------------------------------------


async def test_dashboard_signed_out_says_run_onex_login_and_opens_nothing() -> None:
    runner = _Runner([])
    app = _app(runner, _Account(None))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        await _type(pilot, "/dashboard")
        await pilot.press("enter")
        await pilot.pause()
        assert not isinstance(app.screen, DashboardScreen)
        assert not [c for c in runner.calls if c[:1] == ("dashboard",)]
        assert "onex login" in _log_text(app)


async def test_control_dashboard_signed_in_opens_the_dashboard_tab() -> None:
    app = _app(_Runner([]), _Account(_EMAIL))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        await _type(pilot, "/dashboard")
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)


# -- S6 -----------------------------------------------------------------------


class _Waiting(_Runner):
    """`onex login` waiting for a browser that has not come back yet."""

    def __init__(self) -> None:
        super().__init__([])
        self.finish = asyncio.Event()
        self.cancelled = False

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        self.calls.append(argv)
        try:
            await asyncio.wait_for(self.finish.wait(), 3)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        except TimeoutError:
            return 1
        return 0


async def _until(pilot: Pilot[object], true: Callable[[], bool]) -> bool:
    for _ in range(60):
        if true():
            return True
        await pilot.pause(0.02)
    return False


async def test_esc_cancels_a_sign_in_that_is_waiting_for_the_browser() -> None:
    runner = _Waiting()
    app = _app(runner, _Account(None))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        app.call_later(app._run_prompt, "/login")
        assert await _until(pilot, lambda: ("login", "--code") in runner.calls)
        app.action_escape()
        assert await _until(pilot, lambda: runner.cancelled)


async def test_a_second_sign_in_does_not_start_while_one_waits() -> None:
    runner = _Waiting()
    app = _app(runner, _Account(None))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        app.call_later(app._run_prompt, "/login")
        assert await _until(pilot, lambda: ("login", "--code") in runner.calls)
        app.call_later(app._run_prompt, "/login")
        for _ in range(10):
            await pilot.pause()
        # OMN-27629: the sign-in screen is up, so the second /login starts nothing
        # and opens no second screen.
        assert runner.calls.count(("login", "--code")) == 1
        assert sum(isinstance(s, cli_tui.SignInScreen) for s in app.screen_stack) == 1
        runner.finish.set()
        await app.workers.wait_for_complete()


# -- S7 -----------------------------------------------------------------------


@pytest.mark.parametrize("account", [None, _EMAIL])
@pytest.mark.parametrize("read", ["not landed", "failed"])
async def test_an_unread_status_asks_the_stored_sign_in_before_the_dashboard(
    read: str, account: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: account)
    gate = asyncio.Event()

    async def load() -> ModelTuiStatus:
        if read == "failed":
            raise RuntimeError("models list failed")
        await gate.wait()
        return ModelTuiStatus()

    app = OnexTui(root=cli, runner=_Runner([]), load_status=load)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _type(pilot, "/dashboard")
        await pilot.press("enter")
        await pilot.pause()
        opened = isinstance(app.screen, DashboardScreen)
        gate.set()
        assert opened is (account is not None)


# -- S8 -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "typed",
    [
        "/settings set a b",
        "/settings get a",
        "/settings list",
        "/settings seed",
        "/settings bootstrap-file",
        "/settings --environment dev",
        "/login --no-browser",
        "/logout --help",
    ],
)
async def test_only_the_plain_sign_in_commands_run_in_the_app(typed: str) -> None:
    runner = _Runner([])
    app = _app(runner, _Account(_EMAIL))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await app._run_prompt(typed)
        await app.workers.wait_for_complete()
        await pilot.pause()
        ran = [c for c in runner.calls if c[0] in ("settings", "login", "logout")]
        assert ran == []


# -- S9 -----------------------------------------------------------------------


async def test_a_failed_read_after_a_sign_out_shows_signed_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fail = False

    async def load() -> ModelTuiStatus:
        if fail:
            raise RuntimeError("models list failed")
        return ModelTuiStatus(signed_in=True, account=_EMAIL)

    app = OnexTui(root=cli, runner=_Runner([]), load_status=load)
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert _NAME in _who(app)
        fail = True
        monkeypatch.setattr(cli_tui, "signed_in_account", lambda: None)
        await app._refresh_status()
        await pilot.pause()
        assert app.signed_out()
        assert _NAME not in _who(app)


# -- S10 ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "key", "lands"),
    [("/delegation", "tab", "docker"), ("/docker", "shift+tab", "delegation")],
)
async def test_tab_passes_the_dashboard_while_signed_out(
    start: str, key: str, lands: str
) -> None:
    app = _app(_Runner([]), _Account(None))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await app._run_prompt(start)
        await pilot.pause()
        await pilot.press(key)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert getattr(app.screen, "TAB", None) == lands


async def test_a_blocked_click_on_the_dashboard_keeps_the_open_tab_selected() -> None:
    app = _app(_Runner([]), _Account(None))
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await app._run_prompt("/delegation")
        await pilot.pause()
        # Tabs on top (operator 2026-12-04).
        await pilot.click("#tab-dashboard")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.screen.query_one("#tab-delegation").has_class("-open")


async def test_settings_says_what_the_environment_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = "the OmniNode development service"
    monkeypatch.setattr(
        cli_tui,
        "settings_view",
        lambda _env, _say: {**_view(account=_EMAIL), "environment_label": service},
    )
    app = _app(_Runner([]), _Account(_EMAIL))
    async with app.run_test() as pilot:
        await _type(pilot, "/settings")
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert f"dev ({service})" in app.screen.shown_text()
