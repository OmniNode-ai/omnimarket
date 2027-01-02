# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3, the TUI half: the Local Provider and OpenAI-Compatible rows of /config connect and
disconnect this computer, and say the same as the onex CLI (OMN-28703).

Every key here is pressed, against a stand-in cloud and stand-in model servers. Failure modes,
written before the code:

  C1  the box asks something else than the CLI, or connects without a yes
  C2  the page and `onex cloud status` say different things after a connect or a disconnect
  C3  a connection that another onex made or ended is not seen on the page
  C4  with several servers or models a wrong one is announced, or one of the other row
  C5  it is offered outside cloud dev, or on a hosted provider's row; or a dev connection can
      not be ended any more after a switch of environment
  C6  a yes given in the CLI is asked for again, or a yes for one model counts for another
  C7  signed out, or with a server that does not answer, nothing says why
  C8  onex closes (quit, a closed window, an ended process) and the computer stays offered, or
      onex does not end because a model still thinks
  C9  a small window cuts the question or the key off

Added after a review on 2026-12-30:

  C10 n pressed again before the first connection has the lock starts a second one, and onex
      closes without ending the first
  C11 a cloud task that the computer missed ends without the sentence the CLI has for it
  C12 a closed window cuts the end of a connection off while the cloud still works on it
  C13 quitting waits for the cloud and the person sees nothing
  C14 a damaged settings file, or one another program holds, closes onex
  C15 the look of every second writes to the settings file
  C16 the restart after /update leaves the computer offered, or connects it again unasked
  C17 the key or the address of the server is on the page, in a pop-up or in a log

Added after a review on 2026-12-31:

  C18 the connection file cannot be read, and /config closes onex or says nothing
  C19 the saved server is deleted, damaged or locked while the connection lives, and the page
      does not say that this computer is connected, or n does not end it
  C20 the settings folder is closed, or the file for models written by hand is no text or has
      an odd shape, and /config closes onex
  C21 the row is a moment behind another window, and n does the opposite of what it says there
  C22 the window closes without a signal, and onex breaks down on the way out
  C23 the connection file cannot be read when onex has closed: an error on the terminal, and a
      model that still thinks holds it up
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import re
import signal
import sqlite3
import struct
import termios
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from textual.pilot import Pilot
from textual.widgets import Input, OptionList

from omnimarket.cli.cli_cloud import cloud_group
from omnimarket.handlers.local_settings_file import settings_unreadable_words
from omnimarket.handlers.openai_compatible_endpoint_adapter import record_base_url
from omnimarket.inference.local_byok_credential_adapter import (
    register_local_byok_credential,
)
from omnimarket.nodes.node_model_setup_effect.connection_storage import (
    remove_named_connection,
)
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
    OnexTui,
    ProvidersScreen,
)
from omnimarket.nodes.node_onex_setup_effect.handlers import (
    handler_setup_account_watch,
    handler_setup_own_computer_cli,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from omnimarket.nodes.node_onex_setup_effect.tui_tabs import KeyScreen
from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_cli import (
    end_own_computer,
    hold_own_computer,
    own_servers,
)
from tests.nodes.node_own_computer_connect_effect.conftest import (
    Computer,
    Terminal,
    certificate,
    cloud,
    computer,
)
from tests.nodes.node_own_computer_connect_effect.stand_ins import (
    StandInCloud,
    StandInModelServer,
    until,
    write_environments,
)
from tests.nodes.node_own_computer_connect_effect.test_onex_connect_away_says_so import (
    _Gateway,
)
from tests.nodes.node_own_computer_connect_effect.test_onex_connect_keeps_key_local import (
    KEY,
    _kept_files,
)
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import offline
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _log_text
from tests.unit.nodes.node_onex_setup_effect.update_stand_in import (
    Updater,
    listing,
    ready,
    together,
)

__all__ = ["certificate", "cloud", "computer", "offline"]

pytestmark = [
    pytest.mark.unit,
    pytest.mark.timeout(120),
    pytest.mark.usefixtures("stub_provider_quota_reader"),
]

LOCAL, COMPATIBLE = "local", "openai_compatible"
WIDE, SMALL = (140, 40), (80, 24)
QUESTION = (
    "Cloud tasks of this account can go to this computer, and {model} will then answer "
    "them. Connect?"
)
NOT_CONNECTED = "This computer is not connected to the cloud."
ENDING = "Disconnecting this computer from the cloud"


def _connected(model: str, server: str) -> str:
    return (
        f"This computer is connected to cloud dev and can answer with {model} on {server}. "
        "If another computer of this account is connected too, only one of them gets the "
        "tasks."
    )


def _selection() -> ModelTuiSelection:
    """One model on each of the two rows, and a hosted provider."""
    return ModelTuiSelection(
        entries=(
            sup.model_entry("m", provider=LOCAL, url=sup.LOCAL_URL),
            sup.model_entry("k", provider=COMPATIBLE, url="http://127.0.0.1:8001"),
            sup.model_entry(sup.GEMINI),
        ),
        first=(LOCAL, "m"),
        first_url=sup.LOCAL_URL,
    )


def _app() -> OnexTui:
    return sup.app(chosen=_selection)


def _seen(app: OnexTui) -> str:
    """Everything on the screen now, toasts included, on one line."""
    words = f"{sup.screen_text(app)} {' '.join(sup.toasts(app))}"
    for drawn in "▌│┃":
        words = words.replace(drawn, " ")
    return " ".join(words.split())


def _popups(app: OnexTui, kind: str = "") -> str:
    said = " ".join(sup.toasts(app, kind)).replace("▌", " ")
    return " ".join(said.split())


def _in_details(app: OnexTui) -> str:
    """The whole Details, also what is scrolled out of sight."""
    return " ".join(str(app.screen.query_one("#details").render()).split())


async def _wait(pilot: Pilot[int], app: OnexTui, words: str) -> None:
    assert await sup.until(pilot, lambda: words in _seen(app), 20), (
        f"not seen: {words}\n{sup.screen_text(app)}"
    )


async def _details_say(pilot: Pilot[int], app: OnexTui, words: str) -> None:
    assert await sup.until(
        pilot,
        lambda: isinstance(app.screen, ProvidersScreen) and words in _in_details(app),
        20,
    ), f"not in the Details: {words}\n{sup.screen_text(app)}"


async def _config(app: OnexTui, pilot: Pilot[int]) -> None:
    await sup.start(pilot)
    await sup.command(pilot, "config")
    assert await sup.until(pilot, lambda: isinstance(app.screen, ProvidersScreen))


async def _go_to(app: OnexTui, pilot: Pilot[int], provider: str) -> None:
    """/config, and down to ``provider``."""
    await _config(app, pilot)
    await _go_to_row(app, pilot, provider)


async def _go_to_row(app: OnexTui, pilot: Pilot[int], provider: str) -> None:
    page: Any = app.screen
    for key in ["up"] * 20 + ["down"] * 20:
        if page.current() == provider:
            return
        await pilot.press(key)
    raise AssertionError(f"{provider} is not on the page")


async def _offer(app: OnexTui, pilot: Pilot[int], provider: str = LOCAL) -> None:
    """The row's bottom line names the key."""
    await _go_to(app, pilot, provider)
    await _wait(pilot, app, "n connect")


async def _yes(pilot: Pilot[int]) -> None:
    await pilot.press("down", "enter")


def _agree(computer: Computer) -> None:
    """The yes was given before, so that n connects at once."""
    run = computer.connect()
    run.stop()
    run.ended()


def _status() -> str:
    """What `onex cloud status` says about this computer."""
    said = CliRunner().invoke(cloud_group, ["status"]).output
    return next(line for line in said.splitlines() if "his computer is" in line)


@pytest.mark.parametrize("size", [WIDE, SMALL], ids=["140x40", "80x24"])
@pytest.mark.parametrize(
    ("row", "model", "key"), [(LOCAL, "m", None), (COMPATIBLE, "k", "own-key")]
)
async def test_onex_connect_tui_matches_cli_on_each_row(
    row: str,
    model: str,
    key: str | None,
    size: tuple[int, int],
    computer: Computer,
    cloud: StandInCloud,
) -> None:
    """C1, C2, C9: the same question, and the CLI's own sentence after each step."""
    with StandInModelServer([model], key=key) as server:
        computer.save_server("mine", server.url, [model], key=key)
        app = _app()
        async with app.run_test(size=size, notifications=True) as pilot:
            await _offer(app, pilot, row)
            await _details_say(pilot, app, NOT_CONNECTED)
            assert _status() == NOT_CONNECTED
            await pilot.press("n")
            await _wait(pilot, app, QUESTION.format(model=model))
            await _wait(pilot, app, "Not now")
            assert cloud.heard == []
            await _yes(pilot)
            await _details_say(pilot, app, _connected(model, "mine"))
            await _wait(pilot, app, "n disconnect")
            assert _status() == _connected(model, "mine")
            assert cloud.offered() == [model]
            await pilot.press("n")
            await _details_say(pilot, app, NOT_CONNECTED)
            await _wait(pilot, app, "n connect")
            assert _status() == NOT_CONNECTED
            assert cloud.offered() == []


@pytest.mark.parametrize("answer", ["enter", "escape"])
async def test_onex_connect_tui_matches_cli_nothing_is_sent_without_a_yes(
    answer: str, computer: Computer, cloud: StandInCloud
) -> None:
    """C1: Not now is the marked choice, and Esc means the same."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            await pilot.press("n")
            await _wait(pilot, app, "Connect?")
            await pilot.press(answer)
            assert await sup.until(
                pilot, lambda: isinstance(app.screen, ProvidersScreen)
            )
            await pilot.pause(1.0)
            assert computer.state() == "not_connected"
            assert cloud.heard == []


async def test_onex_connect_tui_matches_cli_a_connection_of_the_cli_is_seen_and_ended(
    computer: Computer, cloud: StandInCloud
) -> None:
    """C3: `onex cloud connect` in another window."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            window = Terminal("connect")
            assert window.reads("Connect?"), window.said
            window.types("y\n")
            assert window.reads("can answer with"), window.said
            await _details_say(pilot, app, _connected("m", "mine"))
            await _wait(pilot, app, "n disconnect")
            await pilot.press("n")
            await _details_say(pilot, app, NOT_CONNECTED)
            await _wait(pilot, app, NOT_CONNECTED)
            assert window.ends() == 0, window.said
            assert cloud.offered() == []


@pytest.mark.parametrize("words", [("disconnect",), None], ids=["disconnect", "logout"])
async def test_onex_connect_tui_matches_cli_the_cli_ends_what_the_tui_connected(
    words: tuple[str, ...] | None, computer: Computer, cloud: StandInCloud
) -> None:
    """C3: the other way round, by a disconnect and by a sign-out."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            await pilot.press("n")
            await _wait(pilot, app, "Connect?")
            await _yes(pilot)
            await _details_say(pilot, app, _connected("m", "mine"))
            window = (
                Terminal(*words, terminal=False)
                if words
                else Terminal(group="logout", terminal=False)
            )
            await _details_say(pilot, app, NOT_CONNECTED)
            assert window.ends() == 0, window.said
            assert cloud.offered() == []


async def test_onex_connect_tui_matches_cli_one_of_several_models_is_picked(
    computer: Computer, cloud: StandInCloud
) -> None:
    """C4: only the row's own servers are listed, and only the picked model is announced."""
    with (
        StandInModelServer(["a", "b"]) as first,
        StandInModelServer(["m"]) as second,
        StandInModelServer(["k"], key="own-key") as other,
    ):
        computer.save_server("one", first.url, ["a", "b"])
        computer.save_server("two", second.url, ["m"])
        computer.save_server("away", other.url, ["k"], key="own-key")
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            await pilot.press("n")
            await _wait(pilot, app, "a on one")
            listed = app.screen.query_one(OptionList)
            names = [
                str(listed.get_option_at_index(at).prompt)
                for at in range(listed.option_count)
            ]
            assert len(names) == 3
            for name, wanted in zip(
                names, ("a on one", "b on one", "m on two"), strict=True
            ):
                assert name.endswith(wanted)
            assert cloud.heard == []
            await pilot.press("down", "enter")
            await _wait(pilot, app, QUESTION.format(model="b"))
            await _yes(pilot)
            await _details_say(pilot, app, _connected("b", "one"))
            assert cloud.offered() == ["b"]
            assert _status() == _connected("b", "one")


async def test_onex_connect_tui_matches_cli_a_hosted_provider_has_no_connect(
    computer: Computer, cloud: StandInCloud
) -> None:
    """C5: on any other row n starts a search, as every letter does."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            await _go_to_row(app, pilot, "openrouter")
            await pilot.pause(1.5)
            assert "n connect" not in _seen(app)
            assert NOT_CONNECTED not in _in_details(app)
            await pilot.press("n")
            await sup.settle(pilot)
            assert app.screen.query_one("#provider-search", Input).value == "n"
            assert cloud.heard == []


async def test_onex_connect_tui_matches_cli_only_dev_offers_it(
    computer: Computer,
    cloud: StandInCloud,
    certificate: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C5: nothing about it in staging, but what is connected to dev can be ended there."""
    with StandInCloud(certificate) as staging, StandInModelServer(["m"]) as server:
        write_environments(
            tmp_path / "environments.json", {"dev": cloud, "staging": staging}
        )
        computer.sign_in("staging", staging)
        computer.save_server("mine", server.url, ["m"])
        monkeypatch.setenv("ONEX_ENV", "staging")
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _go_to(app, pilot, LOCAL)
            await pilot.pause(1.5)
            assert "n connect" not in _seen(app)
            assert NOT_CONNECTED not in _in_details(app)
            monkeypatch.setenv("ONEX_ENV", "dev")
            await _wait(pilot, app, "n connect")
            await pilot.press("n")
            await _wait(pilot, app, "Connect?")
            await _yes(pilot)
            await _details_say(pilot, app, _connected("m", "mine"))
            monkeypatch.setenv("ONEX_ENV", "staging")
            await pilot.pause(1.5)
            await _details_say(pilot, app, _connected("m", "mine"))
            await pilot.press("n")
            assert await sup.until(pilot, lambda: cloud.offered() == [], 20)
            assert staging.heard == []


async def test_onex_connect_tui_matches_cli_a_yes_of_the_cli_counts_for_its_model_only(
    computer: Computer, cloud: StandInCloud
) -> None:
    """C6."""
    with StandInModelServer(["a", "b"]) as server:
        computer.save_server("one", server.url, ["a", "b"])
        run = computer.connect("one", "a")
        run.stop()
        run.ended()
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            await pilot.press("n")
            await _wait(pilot, app, "a on one")
            await pilot.press("enter")
            await _details_say(pilot, app, _connected("a", "one"))
            await pilot.press("n")
            await _details_say(pilot, app, NOT_CONNECTED)
            await _wait(pilot, app, "n connect")
            await pilot.press("n")
            await _wait(pilot, app, "b on one")
            await pilot.press("down", "enter")
            await _wait(pilot, app, QUESTION.format(model="b"))
            await pilot.press("escape")
            assert cloud.offered() == []


class _RealLogout(sup.Backend):
    """Runs `onex logout` as a real process, as the app does; every other command is the stub's."""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        if argv != ("logout",):
            return await super().stream(argv, emit, stdin)
        window = Terminal(group="logout", terminal=False)
        code = await asyncio.to_thread(window.ends)
        for line in window.said.splitlines():
            emit(line)
        return code


@pytest.mark.parametrize("confirmed", [True, False])
async def test_onex_connect_tui_matches_cli_a_sign_out_says_what_may_go_on(
    computer: Computer, cloud: StandInCloud, confirmed: bool
) -> None:
    """The command says it; the app shows the same sentence, and only when there is one."""
    may_count = "it may count this computer as connected for up to 900 seconds"
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        if not confirmed:
            cloud.refuse["detach"] = 503
        app = sup.app(_RealLogout(), chosen=_selection)
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await sup.settle(pilot)
            await sup.command(pilot, "logout")
            assert await sup.until(
                pilot, lambda: "signed out" in _seen(app).lower(), 30
            )
            await sup.settle(pilot)
            # In the log, whole: the notice at the top right has room for its beginning only.
            assert (may_count in _seen(app)) is not confirmed, _seen(app)


@pytest.mark.parametrize("works_locally", [False, True], ids=["start_screen", "local"])
async def test_onex_connect_tui_matches_cli_a_sign_out_in_another_window_says_both(
    computer: Computer,
    cloud: StandInCloud,
    monkeypatch: pytest.MonkeyPatch,
    works_locally: bool,
) -> None:
    """This app holds the connection and another window signs out: the app says that the
    person signed out there, in words and never by the name of a sentence, and the row
    says that this computer is connected no more."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    # The stored sign-in decides here; the other tests of this folder replace that look.
    monkeypatch.setattr(cli_tui, "who_and_how", handler_setup_account_watch.who_and_how)
    asks = [not works_locally]
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: asks[0])
    signed_out = "You signed out in another window."
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            await pilot.press("n")
            await _wait(pilot, app, "Connect?")
            await _yes(pilot)
            await _details_say(pilot, app, _connected("m", "mine"))
            window = Terminal(group="logout", terminal=False)
            # A real onex has to start, disconnect and sign out first.
            assert await sup.until(pilot, lambda: signed_out in _seen(app), 60), _seen(
                app
            )
            assert app.gated() is not works_locally
            assert await asyncio.to_thread(window.ends) == 0, window.said
            assert cloud.offered() == []
            if app.gated():
                asks[0] = False  # as the choice "On this computer" does for good
                await pilot.press("enter")
            await _details_say(pilot, app, NOT_CONNECTED)


async def test_onex_connect_tui_matches_cli_signed_out_says_how_to_sign_in(
    computer: Computer, cloud: StandInCloud
) -> None:
    """C7."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        out = Terminal(group="logout", terminal=False)
        assert out.ends() == 0, out.said
        cloud.heard.clear()
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            await pilot.press("n")
            await _wait(pilot, app, "/login")
            assert "Connect?" not in _seen(app)
            assert cloud.heard == []


async def test_onex_connect_tui_matches_cli_a_silent_server_is_named_in_the_cli_words(
    computer: Computer, cloud: StandInCloud
) -> None:
    """C7: the reason is the sentence `onex cloud status` gives, and nothing was announced."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
    app = _app()
    async with app.run_test(size=WIDE, notifications=True) as pilot:
        await _offer(app, pilot)
        await pilot.press("n")
        await _wait(pilot, app, "Connect?")
        await _yes(pilot)
        assert await sup.until(pilot, lambda: computer.record().reason is not None, 20)
        # Over whatever page is open; the page itself is read below.
        assert await sup.until(
            pilot,
            lambda: "connected: mine does not answer" in _popups(app, "error"),
            20,
        ), _popups(app)
        assert "mine does not answer" in _status()
        # The cause in the same words; the step is the one of the place where it is read.
        cause, _, step = _status().partition(" To try again, ")
        assert "cloud connect" in step, step
        await _details_say(pilot, app, f"{cause} To try again, press n in /config.")
        assert cloud.offered() == []


async def test_onex_connect_tui_matches_cli_the_end_is_read_whole_in_a_small_window(
    computer: Computer, cloud: StandInCloud
) -> None:
    """At 80 columns the notice shows only its beginning, and the person may be on the first page."""
    with StandInModelServer(["m"]) as server, StandInModelServer(["m"]) as other:
        computer.save_server("mine", server.url, ["m"])
        _agree(computer)
        app = _app()
        async with app.run_test(size=SMALL, notifications=True) as pilot:
            await _offer(app, pilot)
            await pilot.press("n")
            assert await sup.until(pilot, lambda: computer.state() == "connected", 20)
            await pilot.press("escape")
            assert await sup.until(
                pilot, lambda: not isinstance(app.screen, ProvidersScreen), 20
            )
            computer.save_server("mine", other.url, ["m"])
            whole = (
                "This computer is not connected: the saved server mine was changed or "
                "removed. If you removed it, save it again first. To try again, press n in /config."
            )
            assert await sup.until(
                pilot, lambda: whole in " ".join(_log_text(app).split()), 40
            ), _log_text(app)


async def test_onex_connect_tui_matches_cli_an_unconfirmed_end_is_said_once(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The connection and the key that ended it both know the sentence; the person reads one."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        _agree(computer)
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            await pilot.press("n")
            assert await sup.until(pilot, lambda: computer.state() == "connected", 20)
            cloud.refuse["detach"] = 503
            await pilot.press("n")
            await _wait(pilot, app, "n connect")
            await pilot.press("escape")  # an error stays up until esc; then the page
            await pilot.press("escape")
            assert await sup.until(
                pilot, lambda: not isinstance(app.screen, ProvidersScreen), 20
            )
            await sup.settle(pilot)
            said = " ".join(_log_text(app).split())
            assert said.count("The cloud did not confirm the disconnect") == 1, said


async def test_onex_connect_tui_matches_cli_the_page_rests_under_another_window(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each look takes time from the keys that are typed in the window above the page."""
    looks: list[float] = []
    look = handler_setup_own_computer_cli._look

    def counted(before: Any) -> Any:
        looks.append(time.monotonic())
        return look(before)

    monkeypatch.setattr(handler_setup_own_computer_cli, "_look", counted)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _go_to(app, pilot, "anthropic")
            await pilot.press("enter")
            assert await sup.until(pilot, lambda: isinstance(app.screen, KeyScreen), 20)
            await pilot.pause(1.5)  # a look that had begun may end
            before = len(looks)
            await pilot.pause(3.5)
            assert len(looks) == before
            await pilot.press("escape")
            assert await sup.until(pilot, lambda: len(looks) > before, 20)


async def test_onex_connect_tui_matches_cli_leaving_the_app_ends_it(
    computer: Computer, cloud: StandInCloud
) -> None:
    """C8: the page may be closed; the connection stays until onex itself ends."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            await pilot.press("n")
            await _wait(pilot, app, "Connect?")
            await _yes(pilot)
            await _details_say(pilot, app, _connected("m", "mine"))
            await pilot.press("escape")
            await sup.settle(pilot)
            task = cloud.send_task(computer.name)
            assert await sup.until(pilot, lambda: cloud.answer_to(task) is not None, 20)
            assert cloud.offered() == ["m"]
        assert cloud.offered() == []
        assert _status() == NOT_CONNECTED


_REAL_WINDOW = """
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect import (
    test_onex_connect_tui_matches_cli_omn28703 as here,
)
from omnimarket.nodes.node_onex_setup_effect import cli_tui
cli_tui.OnexTui = lambda **_: here._app()
cli_tui.tui_command(standalone_mode=False)
"""


def _connected_window(
    computer: Computer, cloud: StandInCloud, server: StandInModelServer
) -> Terminal:
    """onex in a process of its own, on a terminal of its own, connected with n."""
    computer.save_server("mine", server.url, ["m"])
    _agree(computer)
    window = Terminal(code=_REAL_WINDOW)
    assert window._mine is not None
    fcntl.ioctl(window._mine, termios.TIOCSWINSZ, struct.pack("4H", 40, 140, 0, 0))
    os.kill(window.process.pid, signal.SIGWINCH)
    assert window.reads("/config") or window.reads("onex"), window.said
    until(lambda: False, 3)
    window.types("/config\r")
    assert window.reads("change key"), window.said[-3000:]  # OpenRouter's row
    window.types("\x1b[B")
    assert window.reads("n connect"), window.said[-3000:]
    window.types("n")
    assert until(lambda: (window._screen(), cloud.offered())[1] == ["m"], 30), (
        window.said[-3000:]
    )
    return window


def _quit(window: Terminal) -> None:
    window.types("\x1b")
    until(lambda: (window._screen(), False)[1], 1.5)
    window.types("/quit\r")


@pytest.mark.parametrize("way", ["quit", "closed", "ended", "quit_while_it_thinks"])
def test_onex_connect_tui_matches_cli_a_real_window_that_ends_disconnects(
    way: str, computer: Computer, cloud: StandInCloud
) -> None:
    """C8 in a process of its own, on a terminal of its own."""
    with StandInModelServer(["m"]) as server:
        window = _connected_window(computer, cloud, server)
        if way == "quit_while_it_thinks":
            server.chat_seconds = 60
            cloud.send_task(computer.name)
            assert until(lambda: (window._screen(), server.asked_now())[1], 20)
        if way == "closed":
            window.close_window()
            assert until(lambda: window.process.poll() is not None, 20)
        elif way == "ended":
            window.process.terminate()
            window.ends(20)
        else:
            _quit(window)
            assert window.ends(20) == 0, window.said[-3000:]
        assert cloud.offered() == []
        assert computer.state() == "not_connected"
        assert computer.record().reason == "disconnected"


def _slow_to_end(
    cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch, seconds: float
) -> None:
    """From now on the cloud needs ``seconds`` to confirm the end of a connection."""
    real = cloud._detach

    def slow(name: str) -> tuple[int, bytes]:
        time.sleep(seconds)
        return real(name)

    monkeypatch.setattr(cloud, "_detach", slow)


def test_onex_connect_tui_matches_cli_a_closed_window_waits_for_a_slow_cloud(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C12: 7 seconds are within the 10 that the end of a connection may take."""
    with StandInModelServer(["m"]) as server:
        window = _connected_window(computer, cloud, server)
        _slow_to_end(cloud, monkeypatch, 7)
        window.close_window()
        assert until(lambda: window.process.poll() is not None, 40)
        assert window.process.returncode != -signal.SIGALRM, "it was cut off"
        assert computer.record().reason == "disconnected"
        assert cloud.offered() == []


def test_onex_connect_tui_matches_cli_quitting_says_what_it_waits_for(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C13: said while the cloud has not confirmed the end yet, not afterwards."""
    with StandInModelServer(["m"]) as server:
        window = _connected_window(computer, cloud, server)
        ended_before = cloud.story.count("detach")
        _slow_to_end(cloud, monkeypatch, 8)
        _quit(window)
        said = window.reads(ENDING, 7)
        still_waiting = cloud.story.count("detach") == ended_before
        assert window.ends(40) == 0, window.said[-3000:]
        assert (said, still_waiting) == (True, True), window.said[-3000:]
        assert cloud.offered() == []


async def test_onex_connect_tui_matches_cli_a_second_press_starts_no_second_connection(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C10: n again before the first connection has the lock, then the end of onex."""
    real = hold_own_computer
    begun: list[int] = []
    may_go = (threading.Event(), threading.Event())

    def held_back(*args: Any, **kwargs: Any) -> Any:
        at = len(begun)
        begun.append(at)
        may_go[min(at, 1)].wait(40)
        return real(*args, **kwargs)

    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        _agree(computer)
        monkeypatch.setattr(
            handler_setup_own_computer_cli, "hold_own_computer", held_back
        )
        app = _app()
        try:
            async with app.run_test(size=WIDE, notifications=True) as pilot:
                await _offer(app, pilot)
                await pilot.press("n")
                assert await sup.until(pilot, lambda: begun == [0], 20)
                await pilot.press("n")
                await pilot.pause(1.5)
                may_go[0].set()  # the first one gets the lock
                assert await sup.until(pilot, lambda: cloud.offered() == ["m"], 20)
                may_go[1].set()
                await pilot.pause(1.5)
            left_behind = cloud.offered()
        finally:
            for event in may_go:
                event.set()
            # A connection that nobody ends would keep this test run from ending.
            await asyncio.to_thread(end_own_computer, computer.onex)
    assert (left_behind, len(begun)) == ([], 1)


@pytest.mark.parametrize("row_says", ["n connect", "n disconnect"])
async def test_onex_connect_tui_matches_cli_n_never_does_the_opposite_of_its_row(
    row_says: str,
    computer: Computer,
    cloud: StandInCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C21: another window connects or disconnects between two looks. n then only looks again."""
    monkeypatch.setattr(
        handler_setup_own_computer_cli, "packaged_contract_value", lambda *_: 3600.0
    )
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        if row_says == "n connect":
            run.stop()
            run.ended()
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _go_to(app, pilot, LOCAL)
            await _wait(pilot, app, row_says)
            if row_says == "n connect":
                run = await asyncio.to_thread(computer.connect)
                now, true_row = ["m"], "n disconnect"
            else:
                run.stop()
                run.ended()
                now, true_row = [], "n connect"
            assert cloud.offered() == now
            assert row_says in _seen(app)
            tries = len(cloud.attached_models)
            await pilot.press("n")
            await _wait(pilot, app, true_row)
            await pilot.pause(2)
            assert (cloud.offered(), len(cloud.attached_models)) == (now, tries)
        if now:
            run.stop()
            run.ended()


async def test_onex_connect_tui_matches_cli_a_window_closed_without_a_signal(
    computer: Computer, cloud: StandInCloud
) -> None:
    """C22: the thread that watches the window asks onex to end, and knows no app."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        _agree(computer)
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            await pilot.press("n")
            await _details_say(pilot, app, _connected("m", "mine"))
            loop = asyncio.get_running_loop()
            broke: list[str] = []
            loop.set_exception_handler(
                lambda _, what: broke.append(repr(what.get("exception")))
            )
            watcher = threading.Thread(
                target=lambda: loop.call_soon_threadsafe(app.exit, 0)
            )
            watcher.start()
            watcher.join()
            await sup.until(pilot, lambda: app._exit or bool(broke), 15)
            assert broke == []
            assert app._exception is None, type(app._exception).__name__
        assert app.return_code == 0
        assert cloud.offered() == []


async def test_onex_connect_tui_matches_cli_the_last_sentence_cannot_be_read(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C23: the connection has ended long ago; onex closes as if there was nothing to say."""
    let_go: list[bool] = []
    monkeypatch.setattr(
        handler_setup_own_computer_cli,
        "let_threads_end",
        lambda *, failed: let_go.append(failed),
    )
    state = computer.onex / "own-computer.json"
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        _agree(computer)
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot)
            await pilot.press("n")
            await _details_say(pilot, app, _connected("m", "mine"))
            await pilot.press("n")
            await _wait(pilot, app, "n connect")
        state.chmod(0)
        try:
            app.own_computer.leave()
        finally:
            state.chmod(0o600)
    assert let_go == [False]


class _CloudRunner(sup.Backend):
    """Runs the real `onex cloud delegate --json`, whose cloud answers with one ended task."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] != ("cloud", "delegate"):
            return await super().capture(argv, stdin)
        ran = await asyncio.to_thread(
            partial(
                CliRunner().invoke,
                cloud_group,
                list(argv[1:]),
                input=stdin,
                obj={"transport_factory": _Gateway},
            )
        )
        return ran.exit_code, ran.stdout, ran.stderr


async def _told_of_a_task(
    computer: Computer, cloud: StandInCloud, ended: dict[str, Any]
) -> str:
    """The TUI's output after a cloud task that ended so."""
    now = datetime.now(UTC).isoformat()
    _Gateway.receipt_body = {
        "workflow_id": str(uuid.uuid4()),
        "tenant_id": str(cloud.tenant),
        "correlation_id": str(uuid.uuid4()),
        "workflow_type": "delegation",
        "submitted_at": now,
        "completed_at": now,
        "terminal_model_used": "m",
        "terminal_total_tokens": 1,
        "terminal_latency_ms": 1,
        "result_content": None,
        "event_count": 1,
        "projection_row_hash": "a",
        "terminal_event_hash": "b",
        "verifier": "v",
        **ended,
    }
    StoreGatewayCredential(onex_home=computer.onex).save_api_key(
        tenant_slug="stand-in-account",
        api_key="_".join(("onxk", "stand", "in")),
        base_url=cloud.url,
    )
    app = sup.app(_CloudRunner(), chosen=_selection)
    async with app.run_test(size=WIDE, notifications=True) as pilot:
        await sup.start(pilot)
        await pilot.press("shift+tab")
        await sup.settle(pilot)
        assert str(app.query_one("#status").render()).startswith("Cloud"), _seen(app)
        await pilot.press("a", "s", "k", "enter")
        failed = tui_design().glyphs.failed
        ending = "Paris" if ended.get("result_content") else failed
        assert await sup.until(pilot, lambda: ending in _log_text(app), 20), _seen(app)
        await sup.settle(pilot)
        return " ".join(_log_text(app).split())


@pytest.mark.parametrize(
    ("ended", "sentence"),
    [
        (
            {"status": "failed", "terminal_failure_reason": "own-machine-offline"},
            "Your connected computer was away, so its model did not answer this task.",
        ),
        (
            {
                "status": "failed",
                "terminal_failure_code": "own-machine-timeout",
                "terminal_failure_reason": "all tiers failed: own-machine-timeout",
            },
            "Your connected computer did not answer this task in time.",
        ),
        (
            {
                "status": "completed",
                "result_content": "Paris",
                "own_machine_away": "The connected machine 'onex-1' was away when this request was routed, so another model answers it.",
            },
            "Your connected computer was away, so another model answered this task.",
        ),
        (
            {
                "status": "failed",
                "terminal_failure_code": "ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT",
                "terminal_failure_reason": "no provider key is registered for this tenant. "
                "Register a provider key and retry. Own machine away: The connected machine was "
                "away when this request was routed.",
            },
            "Your connected computer was away, and this task failed.",
        ),
        (
            {
                "status": "failed",
                "terminal_failure_reason": "broken Own machine away: The connected machine "
                "'onex-1' was away when this request was routed, so it went to another model.",
            },
            "Your connected computer was away, and this task failed.",
        ),
        (
            {
                "status": "completed",
                "result_content": "Paris",
                "answering_backend": "customer_local",
                "target_runtime_id": "onex-1",
            },
            "Another computer of this account answered this task.",
        ),
    ],
    ids=[
        "away",
        "too_late",
        "another_model",
        "away_and_no_key",
        "away_and_another_model_failed",
        "another_computer",
    ],
)
async def test_onex_connect_tui_matches_cli_a_task_says_the_computer_was_away(
    ended: dict[str, Any], sentence: str, computer: Computer, cloud: StandInCloud
) -> None:
    """C11: the sentences are those of the onex CLI (test_onex_connect_away_says_so.py)."""
    told = await _told_of_a_task(computer, cloud, ended)
    assert told.count(sentence) == 1, told
    if ended["status"] == "failed":
        run, said = r"\(run [0-9a-f]{8}\)", re.escape(sentence)
        # The sentence is the cause, with the run behind it as in the CLI. When another model
        # failed too, that cause and the run come first, and the computer after them.
        after = sentence.endswith("and this task failed.")
        order = f"{run}.* {said}" if after else f"{said} {run}"
        assert re.search(order, told), told
        assert len(re.findall(run, told)) == 1, told
    assert "own-machine" not in told
    assert "onex-1" not in told
    # Only where no cause is known, onex says so; what to do stays beside the sentence.
    unknown = "broken" in str(ended.get("terminal_failure_reason"))
    assert ("onex does not know why (run " in told) is unknown, told
    assert ("Look at the run on your dashboard" in told) is unknown, told


async def test_onex_connect_tui_matches_cli_an_answer_without_words_is_a_failure(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The red sign never stands before a sentence that says that the task was answered."""
    told = await _told_of_a_task(
        computer,
        cloud,
        {
            "status": "completed",
            "result_content": "",
            "answering_backend": "customer_local",
            "target_runtime_id": "onex-1",
        },
    )
    assert "did not finish, and onex does not know why (run " in told, told
    assert "answered this task" not in told, told


async def test_onex_connect_tui_matches_cli_no_other_advice_of_the_cloud_is_shown(
    computer: Computer, cloud: StandInCloud
) -> None:
    """C11, the other side: the TUI names no terminal command, so only these sentences pass."""
    advice = "Run onex cloud something in a terminal."
    told = await _told_of_a_task(
        computer,
        cloud,
        {
            "status": "failed",
            "terminal_failure_reason": "broken",
            "terminal_remediation": advice,
        },
    )
    assert advice not in told


async def _still_open(
    pilot: Pilot[int], app: OnexTui, seen: Callable[[], bool], seconds: float = 20
) -> None:
    """``seen`` comes true, and onex has not broken down before it."""
    await sup.until(pilot, lambda: app._exception is not None or seen(), seconds)
    assert app._exception is None, f"onex closed: {type(app._exception).__name__}"
    assert seen(), _seen(app)


def _tells_nothing(
    app: OnexTui, computer: Computer, server: StandInModelServer, log: str
) -> None:
    """Neither the key nor the address is on the page, in a pop-up, in the log or in a file."""
    places = {
        "the page": sup.screen_text(app),
        "the output": _log_text(app),
        "a pop-up": " ".join(str(said.message) for said in app._notifications),
        "the log": log,
        "a file": _kept_files(computer),
    }
    for place, text in places.items():
        for what, value in {"key": KEY, "address": f"127.0.0.1:{server.port}"}.items():
            assert value not in text, f"the {what} is in {place}"


@pytest.mark.parametrize("met_by", ["the_look", "the_press"])
async def test_onex_connect_tui_matches_cli_a_damaged_store_leaves_onex_open(
    met_by: str,
    computer: Computer,
    cloud: StandInCloud,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """C14: the red panel says it, in the words the page has for a damaged file."""
    caplog.set_level(logging.DEBUG)
    if met_by == "the_press":  # the page looks once, before the damage
        monkeypatch.setattr(
            handler_setup_own_computer_cli,
            "packaged_contract_value",
            lambda *_: 3600.0,
        )
    with StandInModelServer(["k"], key=KEY) as server:
        computer.save_server("mine", server.url, ["k"], key=KEY)
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot, COMPATIBLE)
            computer.store.write_text(f"no database {KEY} {server.url} " * 200)
            if met_by == "the_press":
                await pilot.press("n")
            panel = app.screen.query_one("#damaged")
            await _still_open(pilot, app, lambda: bool(panel.display))
            said = " ".join(str(panel.render()).split())
            assert said == settings_unreadable_words(computer.store)
            _tells_nothing(app, computer, server, caplog.text)
    assert cloud.heard == []


async def test_onex_connect_tui_matches_cli_a_store_in_use_leaves_onex_open(
    computer: Computer, cloud: StandInCloud, caplog: pytest.LogCaptureFixture
) -> None:
    """C14: another program holds the file. It is not damaged, so nobody is told to move it."""
    caplog.set_level(logging.DEBUG)
    with StandInModelServer(["k"], key=KEY) as server:
        computer.save_server("mine", server.url, ["k"], key=KEY)
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot, COMPATIBLE)
            other = sqlite3.connect(computer.store)
            try:
                other.execute("PRAGMA locking_mode = EXCLUSIVE")
                other.execute("BEGIN EXCLUSIVE")
                with pytest.raises(sqlite3.OperationalError):  # it is in the way
                    await asyncio.to_thread(own_servers)
                await pilot.pause(1.5)
                assert app._exception is None, type(app._exception).__name__
                await pilot.press("n")
                await _still_open(
                    pilot, app, lambda: "just now" in _popups(app, "error"), 30
                )
                assert not app.screen.query_one("#damaged").display
                _tells_nothing(app, computer, server, caplog.text)
            finally:
                other.close()
            await _still_open(pilot, app, lambda: "n connect" in _seen(app))
            await pilot.press("n")
            await _still_open(pilot, app, lambda: "Connect?" in _seen(app))
            await pilot.press("escape")
    assert cloud.heard == []


@pytest.mark.parametrize(
    ("fault", "words"),
    [
        ("closed_folder", "permissions and those of its folder"),
        (
            "closed_file",
            "delegation.sqlite and",
        ),
        ("no_text", "could not read your local models in"),
        ("no_such_date", "could not read your local models in"),
        ("odd_tag", "could not read your local models in"),
        ("odd_shape", "bifrost_overrides.yaml. To try again, press n in /config."),
    ],
)
async def test_onex_connect_tui_matches_cli_settings_nobody_can_read_leave_onex_open(
    fault: str,
    words: str,
    computer: Computer,
    cloud: StandInCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """C20: the page looks again and again; n says what to look at, and works once the files are right."""
    caplog.set_level(logging.DEBUG)
    folder = computer.store.parent
    by_hand = folder / "bifrost_overrides.yaml"
    with StandInModelServer(["k"], key=KEY) as server:
        computer.save_server("mine", server.url, ["k"], key=KEY)
        right = by_hand.read_bytes() if by_hand.exists() else b"backends: []\n"
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot, COMPATIBLE)
            try:
                if fault == "closed_folder":
                    folder.chmod(0)
                elif fault == "closed_file":
                    computer.store.chmod(0)
                elif fault == "no_such_date":
                    by_hand.write_text("backends: 2026-13-01\n")
                elif fault == "odd_tag":
                    by_hand.write_text("backends: !!bool foo\n")
                elif fault == "no_text":
                    by_hand.write_bytes(b"\xff\xfe\x00" + right)
                else:
                    by_hand.write_text("backends: 5\n")
                with pytest.raises(
                    (
                        OSError,
                        ValueError,
                        TypeError,
                        KeyError,
                        sqlite3.OperationalError,
                    )
                ):  # it is in the way
                    await asyncio.to_thread(own_servers)
                await pilot.pause(2.5)  # two looks at least
                assert app._exception is None, type(app._exception).__name__
                await pilot.press("n")
                await _still_open(
                    pilot, app, lambda: "could not read" in _popups(app, "error")
                )
                _tells_nothing(app, computer, server, caplog.text)
            finally:
                folder.chmod(0o700)
                computer.store.chmod(0o600)
                by_hand.write_bytes(right)
            await _still_open(pilot, app, lambda: "n connect" in _seen(app))
            await pilot.press("n")
            await _still_open(pilot, app, lambda: "Connect?" in _seen(app))
            await pilot.press("escape")
            for _ in range(3):  # the box, a notice, the page
                if isinstance(app.screen, ProvidersScreen):
                    await pilot.press("escape")
                    await sup.settle(pilot)
            # The notice shows only the beginning; here the sentence is whole. A path can break anywhere.
            await _still_open(
                pilot,
                app,
                lambda: "".join(words.split()) in "".join(_log_text(app).split()),
            )
    assert cloud.heard == []


async def test_onex_connect_tui_matches_cli_an_unreadable_connection_file_is_said(
    computer: Computer, cloud: StandInCloud
) -> None:
    """C18: on the row and after n; the row is as before once the file can be read again."""
    lock = computer.onex / "own-computer.lock"
    said = f"onex cannot read the connection file {lock} (Permission denied)"
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        _agree(computer)
        lock.chmod(0)
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _go_to(app, pilot, LOCAL)
            await _still_open(pilot, app, lambda: said in _in_details(app))
            await pilot.press("n")
            await _still_open(
                pilot,
                app,
                lambda: "cannot read the connection file" in _popups(app, "error"),
            )
            lock.chmod(0o600)
            await _still_open(pilot, app, lambda: NOT_CONNECTED in _in_details(app))
            assert said not in _in_details(app)


@pytest.mark.parametrize(
    ("lost", "opened"),
    [
        ("deleted", "before"),
        ("deleted", "after"),
        ("damaged", "before"),
        ("damaged", "after"),
        ("locked", "after"),
    ],
)
async def test_onex_connect_tui_matches_cli_a_connection_without_its_server_can_be_ended(
    lost: str, opened: str, computer: Computer, cloud: StandInCloud
) -> None:
    """C19: another onex holds it, and does not look at its server during this test."""

    def lose() -> None:
        if lost == "deleted":
            remove_named_connection("mine", db_path=computer.store)
        elif lost == "damaged":
            computer.store.write_text("no database " * 200)
        else:
            other.execute("PRAGMA locking_mode = EXCLUSIVE")
            other.execute("BEGIN EXCLUSIVE")

    def page() -> str:
        """What the person can see of the state: the Details, or the red panel."""
        panel = app.screen.query_one("#damaged")
        words = str(panel.render()) if panel.display else _in_details(app)
        return " ".join(words.split())

    def without_own_servers() -> ModelTuiSelection:
        hosted = sup.model_entry(sup.GEMINI)
        return ModelTuiSelection(entries=(hosted,), first=(hosted.provider, sup.GEMINI))

    removed = lost == "deleted" and opened == "after"
    app = sup.app(chosen=without_own_servers if removed else _selection)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect(server_check_seconds=60)
        other = sqlite3.connect(computer.store)
        try:
            if opened == "after":
                lose()
            async with app.run_test(size=WIDE, notifications=True) as pilot:
                await _config(app, pilot)
                if lost != "damaged" or opened == "before":  # else there are no rows
                    await _go_to_row(app, pilot, LOCAL)
                if opened == "before":
                    await _details_say(pilot, app, _connected("m", "mine"))
                    lose()
                    await pilot.pause(2.5)  # two looks at least
                # A locked store is waited for before the page is first drawn from it.
                await _still_open(
                    pilot,
                    app,
                    lambda: _connected("m", "mine") in page(),
                    20 if lost == "locked" else 5,
                )
                if lost == "damaged":  # the page's own read of the models says less
                    app.settings_damaged = settings_unreadable_words(computer.store)
                    page_now: Any = app.screen
                    page_now._fill()
                    assert _connected("m", "mine") not in page()
                    await _still_open(
                        pilot, app, lambda: _connected("m", "mine") in page(), 5
                    )
                assert "n disconnect" in _seen(app) or "Press n to disconnect" in page()
                assert bool(app.screen.query_one("#damaged").display) == (
                    lost == "damaged"
                )
                assert cloud.offered() == ["m"]
                await pilot.press("n")
                await _still_open(pilot, app, lambda: cloud.offered() == [], 10)
                await _still_open(
                    pilot, app, lambda: _connected("m", "mine") not in page()
                )
                assert "n to disconnect" not in page()
            assert run.ended().reason == "disconnected"
        finally:
            other.close()


async def test_onex_connect_tui_matches_cli_looking_writes_nothing_to_the_store(
    computer: Computer, cloud: StandInCloud
) -> None:
    """C15: a server saved before servers had names, looked at for some seconds."""
    with StandInModelServer(["k"], key=KEY) as server:
        reference = register_local_byok_credential(
            COMPATIBLE, KEY, models=["k"], db_path=computer.store
        )
        record_base_url(reference, server.url, db_path=computer.store)
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot, COMPATIBLE)
            before = computer.store.stat().st_mtime_ns
            await pilot.pause(3.5)
            assert computer.store.stat().st_mtime_ns == before
            assert "n connect" in _seen(app)


async def test_onex_connect_tui_matches_cli_a_restart_after_an_update_disconnects(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C16: the new onex takes the place of this one with nothing connected, and asks for n."""
    updater = Updater()
    monkeypatch.setattr(cli_tui, "_updater", lambda: updater)
    try:
        with StandInModelServer(["m"]) as server:
            computer.save_server("mine", server.url, ["m"])
            _agree(computer)
            app = _app()
            async with app.run_test(size=WIDE, notifications=True) as pilot:
                await _offer(app, pilot)
                await pilot.press("n")
                await _details_say(pilot, app, _connected("m", "mine"))
                await pilot.press("escape")
                await sup.settle(pilot)
                await sup.command(pilot, "update")
                await _wait(pilot, app, "Update now")
                await pilot.pause(0.5)
                await pilot.press("enter")
                updater.say(listing(), together(), ready())
                await _wait(pilot, app, "Restart now")
                assert cloud.offered() == ["m"]
                await pilot.pause(0.5)
                await pilot.press("enter")
                await sup.until(pilot, lambda: app.return_value is not None, 20)
            assert app.return_value == cli_tui.RESTART
            assert cloud.offered() == []
            assert _status() == NOT_CONNECTED
            announced = len(cloud.attached_models)
            again = _app()
            async with again.run_test(size=WIDE, notifications=True) as pilot:
                await _offer(again, pilot)
                await pilot.pause(1.5)
                assert len(cloud.attached_models) == announced
    finally:
        updater.over.set()
        updater.answers.set()
        # As above: a connection that is left would keep this test run from ending.
        await asyncio.to_thread(end_own_computer, computer.onex)


async def test_onex_connect_tui_matches_cli_key_and_address_are_on_no_page_and_in_no_log(
    computer: Computer, cloud: StandInCloud, caplog: pytest.LogCaptureFixture
) -> None:
    """C17: connected, after a task, with a refused key and with a server that is gone."""
    caplog.set_level(logging.DEBUG)
    with StandInModelServer(["k"], key=KEY) as server:
        computer.save_server("mine", server.url, ["k"], key=KEY)
        _agree(computer)
        app = _app()
        async with app.run_test(size=WIDE, notifications=True) as pilot:
            await _offer(app, pilot, COMPATIBLE)
            await pilot.press("n")
            await _details_say(pilot, app, _connected("k", "mine"))
            task = cloud.send_task(computer.name)
            assert await sup.until(pilot, lambda: cloud.answer_to(task) is not None, 20)
            _tells_nothing(app, computer, server, caplog.text)
            await pilot.press("n")
            await _details_say(pilot, app, NOT_CONNECTED)
            for reason in ("mine refused its saved key", "mine does not answer"):
                await _wait(pilot, app, "n connect")
                if "refused" in reason:
                    server.key = "another-key"
                else:
                    server.stop()
                await pilot.press("n")
                await _details_say(pilot, app, reason)
                _tells_nothing(app, computer, server, caplog.text)
        # The search works: the key went to the one place it may go.
        assert any(KEY in h.headers.get("authorization", "") for h in server.heard)
        assert caplog.text
