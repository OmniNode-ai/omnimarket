# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC9: the sign-in failures an independent review of #7229 found.

The settings cases run the real sign-in node against a throwaway home and a
closed local port; only ``onex`` subprocesses are replaced.

Failure modes:
  F1  a switch whose HTTP client cannot be built closes the app with a traceback.
  F2  a switch whose server cannot revoke shows the node's raw reason: the
      exception name and the server's address.
  F3  the raw text of a failure is thrown away instead of going to the DEBUG
      log, or the log is given the sign-in code.
  F4  a cause that stays (a broken config.yaml) is answered with "try again"
      every time, so the person never learns what is wrong.
  F5  /logout says nothing when the server did not confirm the sign-out (AC9 of
      OMN-25070), or says it when the server did.
  F6  a settings read that keeps failing says to open /settings again for ever.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from pydantic import SecretStr
from rich.text import Text
from textual.pilot import Pilot
from textual.widgets import Button, Static

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in_cli
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import choose
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root, _Runner, _type

pytestmark = pytest.mark.unit

#: Nothing listens here, so the sign-in server is unreachable.
ISSUER = "http://127.0.0.1:9/realms/ac9"
EMAIL = "person@example.test"
#: Taken before the folder's conftest stands a signed-in person in for it.
STORED_ACCOUNT = cli_tui.signed_in_account


def _store_session(home: Path, environment: str) -> None:
    StoreSignInSession(onex_home=home / ".onex").save(
        ModelSignInSession(
            environment=environment,
            issuer=ISSUER,
            client_id="onex-cli",
            email=EMAIL,
            name=None,
            subject="subject",
            token_endpoint=f"{ISSUER}/token",
            revocation_endpoint=f"{ISSUER}/revoke",
            access_token=SecretStr("access-value"),
            refresh_token=SecretStr("refresh-value"),
            access_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home signed in to ``dev``, with ``staging`` to switch to."""
    for name in [n for n in os.environ if n.lower().endswith("_proxy")]:
        monkeypatch.delenv(name)
    folder = tmp_path / "home"
    (folder / ".onex").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda _: folder))
    environments = tmp_path / "environments.yaml"
    row = {
        "issuer": ISSUER,
        "client_id": "onex-cli",
        "dashboard": "http://127.0.0.1:9/dashboard",
        "gateway": "http://127.0.0.1:9/gateway",
    }
    environments.write_text(
        yaml.safe_dump(
            {
                "default_environment": "dev",
                "environments": {"dev": row, "staging": row},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(environments))
    monkeypatch.setattr(cli_tui.LaunchStore, "_path", tmp_path / "launches")
    monkeypatch.setattr(cli_tui.ThemeStore, "_path", tmp_path / "theme")
    monkeypatch.setattr(cli_tui, "_default_read_server", lambda *_: {})
    monkeypatch.setattr(cli_tui.OnexTui, "_who", lambda _: Text(""))
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: True)
    monkeypatch.setattr(cli_tui, "signed_in_account", STORED_ACCOUNT)
    _store_session(folder, "dev")
    return folder


async def _switch_to_staging(pilot: Pilot[int], app: cli_tui.OnexTui) -> None:
    await sup.settle(pilot)
    await _type(pilot, "/settings")
    await pilot.press("enter")
    await sup.settle(pilot, 30)
    app.screen.query_one("#env-staging", Button).press()
    await sup.settle(pilot, 10)
    await app.workers.wait_for_complete()
    await sup.settle(pilot, 30)


def _settings_note(app: cli_tui.OnexTui) -> str:
    screen = next(s for s in app.screen_stack if isinstance(s, cli_tui.SettingsScreen))
    return str(screen.query_one("#snote", Static).render())


# F1 (OMN-27629 AC2: a switch signs nobody out, so it builds no sign-in client and a
# client that cannot be built cannot stop it)
@pytest.mark.parametrize("size", sup.SIZES)
async def test_a_switch_with_a_broken_proxy_still_switches_and_shows_nothing_raw(
    size: tuple[int, int], home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALL_PROXY", "socks://127.0.0.1:1080")
    app = sup.app(_Runner([]))
    async with app.run_test(size=size) as pilot:
        await _switch_to_staging(pilot, app)
        assert isinstance(app.screen, cli_tui.SignInScreen)  # staging asks for its own
        text = sup.screen_text(app)
        assert "socks" not in text, text
        assert "ValueError" not in text, text


# F2
@pytest.mark.parametrize("size", sup.SIZES)
async def test_a_switch_with_the_network_down_keeps_the_old_sign_in_and_says_nothing_raw(
    size: tuple[int, int], home: Path
) -> None:
    app = sup.app(_Runner([]))
    async with app.run_test(size=size) as pilot:
        await _switch_to_staging(pilot, app)
        # The sign-in screen covers Settings until staging is signed in to.
        assert isinstance(app.screen, cli_tui.SignInScreen)
        _store_session(home, "staging")
        app.sync_gate()
        await sup.settle(pilot, 30)
        assert isinstance(app.screen, cli_tui.SettingsScreen)
        note = " ".join(_settings_note(app).split())
        text = sup.screen_text(app)
        for raw in ("ConnectError", "realms", "cannot reach"):
            assert raw not in note, note
            assert raw not in text, text
        assert "Signed out" not in note, note
        # dev's own sign-in is still on disk: coming back finds it valid.
        assert StoreSignInSession(onex_home=home / ".onex").load("dev") is not None


#: What the failing part says, which may reach the DEBUG log and nothing else.
RAW = "RAW-CAUSE [Errno 13] config.yaml is not valid YAML"
CODE_LINE = (
    "If the link does not open automatically, please visit "
    "https://auth.example.test/device and enter code WDJB-MJHT to complete sign-in."
)


class _Failing(_Runner):
    """A sign-in or sign-out that says why and exits 1, or cannot start."""

    def __init__(self, *, starts: bool = True) -> None:
        super().__init__([])
        self.starts = starts

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        self.calls.append(argv)
        if not self.starts:
            raise OSError(RAW)
        if argv[0] == "login":
            emit(CODE_LINE)
        emit(f"Error: {RAW}")
        return 1


# F3
@pytest.mark.parametrize(
    "case",
    ["sign-in", "sign-in-start", "logout", "logout-start", "settings", "switch"],
)
async def test_the_raw_cause_goes_to_the_debug_log_only(
    case: str,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger=cli_tui.__name__)
    if case.startswith("sign-in"):
        monkeypatch.setattr(cli_tui, "signed_in_account", lambda: None)
    if case in ("settings", "switch"):

        def view(environment: str | None, say: object) -> dict[str, object]:
            if case == "settings":
                raise ValueError(RAW)
            assert callable(say)
            say(f"The server-side sign-out could not be confirmed: {RAW}")
            return {"environment": "staging", "environments": ["dev", "staging"]}

        monkeypatch.setattr(cli_tui, "settings_view", view)
    app = sup.app(_Failing(starts=not case.endswith("-start")))
    async with app.run_test(size=sup.SIZES[1], notifications=True) as pilot:
        await sup.settle(pilot)
        if case.startswith("sign-in"):
            await choose(pilot, app, "sign-in")
        else:
            command = "/logout" if case.startswith("logout") else "/settings"
            await _type(pilot, command)
            await pilot.press("enter")
        await sup.settle(pilot, 30)
        await app.workers.wait_for_complete()
        await sup.settle(pilot)
        assert "RAW-CAUSE" not in sup.screen_text(app)
    records = [r for r in caplog.records if r.name == cli_tui.__name__]
    formatter = logging.Formatter("%(message)s")
    holding = [r for r in records if "RAW-CAUSE" in formatter.format(r)]
    assert holding, [formatter.format(r) for r in records]
    assert {r.levelno for r in holding} == {logging.DEBUG}
    assert not [r for r in records if "WDJB-MJHT" in formatter.format(r)]


class _Codes(_Runner):
    """Exits with each of ``codes`` in turn."""

    def __init__(self, *codes: int) -> None:
        super().__init__([])
        self.codes = list(codes)

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        self.calls.append(argv)
        return self.codes.pop(0)


async def _run_command(pilot: Pilot[int], app: cli_tui.OnexTui, command: str) -> str:
    """Type a command, wait for it, and return the screen on one line."""
    await _type(pilot, command)
    await pilot.press("enter")
    await sup.settle(pilot, 10)
    await app.workers.wait_for_complete()
    await sup.settle(pilot, 10)
    return " ".join(sup.screen_text(app).split())


# F4
@pytest.mark.parametrize("size", sup.SIZES)
async def test_a_sign_in_that_fails_twice_says_what_to_do_instead(
    size: tuple[int, int], home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: None)
    app = sup.app(_Codes(1, 1))
    async with app.run_test(size=size) as pilot:
        await sup.settle(pilot)
        shown = []
        for _ in range(2):
            await choose(pilot, app, "sign-in")
            await sup.settle(pilot, 10)
            await app.workers.wait_for_complete()
            await sup.settle(pilot, 10)
            said = app.screen.query_one("#gate-said", Static).render()
            shown.append(" ".join(str(said).split()))
        assert "Choose “With OmniNode” to try again" in shown[0]
        assert "run onex login in your terminal to see why" in shown[1]
        assert "try again" not in shown[1]
        text = " ".join(sup.screen_text(app).split())
        assert "run onex login in your terminal" in text, text
        assert "Quit" in text, text


# F4 (OMN-27629: /login opens the sign-in screen, which says it there; see
# test_a_login_from_the_prompt_that_fails_twice_says_what_to_do_instead)
@pytest.mark.parametrize("command", ["logout"])
async def test_a_command_that_fails_twice_says_what_to_do_instead(
    command: str, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)
    app = sup.app(_Codes(1, 1))
    async with app.run_test(size=sup.SIZES[1]) as pilot:
        await sup.settle(pilot)
        again = f"run onex {command} in your terminal to see why"
        first = await _run_command(pilot, app, f"/{command}")
        assert f"Try /{command} again" in first, first
        assert again not in first, first
        second = await _run_command(pilot, app, f"/{command}")
        assert again in second, second
        assert second.count(f"Try /{command} again") == 1, second


# F4, OMN-27629: /login while signed out runs a plain sign-in on its screen.
async def test_a_login_from_the_prompt_that_fails_twice_says_what_to_do_instead(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: None)
    runner = _Codes(1, 1)
    app = sup.app(runner)
    async with app.run_test(size=sup.SIZES[1]) as pilot:
        await sup.settle(pilot)
        first = await _run_command(pilot, app, "/login")
        failed = cli_tui._say("gate_failed", choice="Sign in")
        assert " ".join(failed.split()) in first, first
        await pilot.press("enter")  # Sign in, the first choice
        await sup.settle(pilot, 10)
        await app.workers.wait_for_complete()
        await sup.settle(pilot, 10)
        second = " ".join(sup.screen_text(app).split())
        assert " ".join(cli_tui._say("gate_failed_again").split()) in second, second
        signs = [c for c in runner.calls if c[:1] == ("login",)]
        assert signs == [("login", "--code"), ("login", "--code")], runner.calls


# F4: only failures in a row count
async def test_a_success_starts_the_count_again(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)
    app = sup.app(_Codes(1, 0, 1))
    async with app.run_test(size=sup.SIZES[1]) as pilot:
        await sup.settle(pilot)
        for _ in range(3):
            text = await _run_command(pilot, app, "/logout")
        assert text.count("Try /logout again") == 2, text
        assert "in your terminal" not in text, text


class _RealLogout(_Runner):
    """Runs the sign-in node's own ``onex logout`` in this process."""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        self.calls.append(argv)
        assert argv == ("logout",)
        result = await asyncio.to_thread(
            CliRunner().invoke, sign_in_cli.logout_command, []
        )
        for line in result.output.splitlines():
            emit(line)
        return result.exit_code


UNCONFIRMED = "the sign-in server did not confirm it"


def _app(runner: _Runner) -> cli_tui.OnexTui:
    """The TUI with a status that says who is signed in, as every read in onex does."""

    async def status() -> cli_tui.ModelTuiStatus:
        account = cli_tui.signed_in_account()
        return cli_tui.ModelTuiStatus(
            models=3,
            delegation="hook",
            hooks={"prompt_hook": "installed"},
            signed_in=account is not None,
            account=account,
        )

    return cli_tui.OnexTui(root=_root, runner=runner, load_status=status)


def _shown(app: cli_tui.OnexTui) -> str:
    """The sign-in screen's own line when it is up, else the screen; on one line."""
    if isinstance(app.screen, cli_tui.SignInScreen):
        said = str(app.screen.query_one("#gate-said", Static).render())
        assert said.split()[0] in sup.screen_text(app)
        return " ".join(said.split())
    return " ".join(sup.screen_text(app).split())


# F5
@pytest.mark.parametrize("gated", [True, False])
@pytest.mark.parametrize("size", sup.SIZES)
async def test_a_logout_the_server_did_not_confirm_says_so(
    size: tuple[int, int],
    gated: bool,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger=cli_tui.__name__)
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: gated)
    app = _app(_RealLogout([]))
    async with app.run_test(size=size) as pilot:
        await sup.settle(pilot)
        await _run_command(pilot, app, "/logout")
        await sup.settle(pilot, 30)
        assert cli_tui.signed_in_account() is None
        assert isinstance(app.screen, cli_tui.SignInScreen) is gated
        shown = _shown(app)
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 29): one name each thing: "this computer".
        assert "You are signed out on this computer" in shown, shown
        assert UNCONFIRMED in shown, shown
        assert "Check your connection" in shown, shown
        text = sup.screen_text(app)
        for raw in ("ConnectError", "realms", "cannot reach"):
            assert raw not in text, text
    raw_records = [r for r in caplog.records if "ConnectError" in r.getMessage()]
    assert {r.levelno for r in raw_records} == {logging.DEBUG}


# F5: a confirmed sign-out says nothing about the server
@pytest.mark.parametrize("gated", [True, False])
async def test_a_confirmed_logout_does_not_warn(
    gated: bool, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: gated)
    app = sup.app(_Codes(0))
    async with app.run_test(size=sup.SIZES[1]) as pilot:
        await sup.settle(pilot)
        StoreSignInSession(onex_home=home / ".onex").clear("dev")
        text = await _run_command(pilot, app, "/logout")
        assert UNCONFIRMED not in text, text
        assert UNCONFIRMED not in _shown(app)


async def _read_settings(pilot: Pilot[int], app: cli_tui.OnexTui) -> str:
    """Open /settings, return its note on one line, and close it."""
    await _run_command(pilot, app, "/settings")
    note = " ".join(_settings_note(app).split())
    assert note.split()[-1] in sup.screen_text(app)
    await pilot.press("escape")
    await sup.settle(pilot, 10)
    return note


# F6
@pytest.mark.parametrize("size", sup.SIZES)
async def test_a_settings_read_that_keeps_failing_says_what_to_do_instead(
    size: tuple[int, int], home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)
    (home / ".onex" / "config.yaml").write_text("sign_in: [\n", encoding="utf-8")
    app = sup.app(_Runner([]))
    async with app.run_test(size=size) as pilot:
        await sup.settle(pilot)
        first = await _read_settings(pilot, app)
        second = await _read_settings(pilot, app)
    assert "open /settings again" in first, first
    assert "run onex settings in your terminal to see why" in second, second
    assert "open /settings again" not in second, second
    assert "YAML" not in second, second
    # The step it names does say why.
    result = CliRunner().invoke(sign_in_cli.settings_command, [])
    assert result.exit_code != 0
    assert "not valid YAML" in result.output


# F6: only failures in a row count
async def test_a_settings_read_that_works_starts_the_count_again(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcomes = [False, True, False]

    def view(environment: str | None, say: object) -> dict[str, object]:
        if not outcomes.pop(0):
            raise OSError("cannot read")
        # The page names who is signed in, as in onex: both read one saved file.
        account = cli_tui.signed_in_account()
        return {"environment": "dev", "account": account, "environments": ["dev"]}

    monkeypatch.setattr(cli_tui, "settings_view", view)
    app = sup.app(_Runner([]))
    async with app.run_test(size=sup.SIZES[1]) as pilot:
        await sup.settle(pilot)
        notes = []
        for _ in range(3):
            await _run_command(pilot, app, "/settings")
            notes.append(" ".join(_settings_note(app).split()))
            await pilot.press("escape")
            await sup.settle(pilot, 10)
    assert "open /settings again" in notes[2], notes
    assert not outcomes
