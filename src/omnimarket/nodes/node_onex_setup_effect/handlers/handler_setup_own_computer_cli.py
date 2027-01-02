# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Connect this computer from the Local Provider and OpenAI-Compatible rows of /config (OMN-28703).

It runs the functions of ``onex cloud connect`` and ``onex cloud disconnect``. The state is their
file, read again every second while the page is open and no window lies over it, so another onex
window counts as well.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import sqlite3
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import copy_context
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, Protocol, get_args

import click
from omnibase_core.cli.cli_user_config import user_config_path
from omnibase_core.errors.model_onex_error import ModelOnexError
from rich.console import RenderableType
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.models.model_own_computer import (
    EnumOwnComputerReason,
    EnumOwnComputerState,
    ModelOwnComputerRecord,
    ModelOwnComputerSettings,
    ModelOwnComputerYes,
)
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    run_environment,
)
from omnimarket.nodes.node_onex_setup_effect.cli_selection import SelectList
from omnimarket.nodes.node_onex_setup_effect.cli_shell import say
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    stop_running,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_own_computer import (
    ModelSetupOwnComputer,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _BYOK_STORE,
    _SETTINGS_FILE,
    _lazy,
    _printable,
)
from omnimarket.nodes.node_onex_setup_effect.tui_tabs import YesNoScreen
from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_cli import (
    choose_own_computer,
    end_own_computer,
    hold_own_computer,
    how_it_ended,
    let_threads_end,
    own_servers,
    servers_unread_words,
    signed_in_here,
)
from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
    OwnComputerRecord,
    own_computer_state,
    own_computer_words,
    still_counted,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_connect import (
        OwnComputerSwitch,
    )

__all__ = [
    "EndingScreen",
    "HandlerSetupOwnComputer",
    "OwnComputerApp",
    "OwnComputerScreen",
    "WhichModelScreen",
]

#: The log of the onex TUI, which these lines belong to.
_LOG = logging.getLogger("omnimarket.nodes.node_onex_setup_effect.cli_tui")

#: How long onex may take to end by itself once its window has closed (OMN-26620 AC186).
_HUNG_UP_SECONDS: int = packaged_contract_value(
    "omnimarket.nodes.node_onex_setup_effect", "tui_bounds", "hung_up_seconds"
)


class ProtocolSayEnd(Protocol):
    """Says how something ended, over whatever is open."""

    def __call__(self, line: Text, *, ok: bool) -> None:
        """Show it."""
        raise NotImplementedError


class OwnComputerScreen(YesNoScreen):
    """The question of ``onex cloud connect``, Not now by default."""

    NAME = "own-computer"
    SAYS = ("own_computer_question", "own_computer_about")
    CHOICES = {"no": "in_cloud_not_now", "yes": "own_computer_yes"}


class WhichModelScreen(YesNoScreen):
    """Which of the row's saved models answers; ``picked`` is its place in the list."""

    NAME = "own-models"
    SAYS = ("own_computer_which",)
    CHOICES = {}

    def __init__(self, models: Sequence[str]) -> None:
        super().__init__()
        self._models = models
        self.picked = 0

    def compose(self) -> ComposeResult:
        listed = {str(at): model for at, model in enumerate(self._models)}
        with Vertical():
            yield Static(say("own_computer_which"), id=f"{self.NAME}-said")
            yield SelectList(listed, id=f"{self.NAME}-choices")
            yield Static(say("signed_in_keys"), classes="ask-keys")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        event.prevent_default()  # the class above would read it as "no"
        self.picked = event.option_index
        self.dismiss(True)


class EndingScreen(YesNoScreen, inherit_bindings=False):
    """What onex waits for before it closes. No key takes it away: it ends by itself."""

    NAME = "own-ending"
    SAYS = ("own_computer_ending",)
    CHOICES = {}
    AUTO_FOCUS = ""

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(say(self.SAYS[0]), id=f"{self.NAME}-said")


class _Seen(NamedTuple):
    """What the page draws, as last read from this computer."""

    #: The rows that have a server which can answer: local, openai_compatible.
    rows: frozenset[str]
    held: bool
    words: str
    #: The sentence for a damaged settings file, else None.
    damaged: str | None = None

    def panel(self) -> str | None:
        """What stands in place of the rows when that file is damaged. A connection lives on
        without it, so its state is said there too."""
        if self.damaged is None or not self.held:
            return self.damaged
        return say("own_computer_held", damaged=self.damaged, state=self.words)


_NOTHING_SEEN = _Seen(frozenset(), False, "")

#: Every row that n can be for.
_OWN_ROWS: tuple[str, ...] = get_args(
    ModelSetupOwnComputer.model_fields["provider"].annotation
)


class _Held:
    """The connection this onex holds, in a thread with an event loop of its own: a busy page
    does not hold up a task, and a slow cloud does not hold up the page."""

    def __init__(
        self,
        onex_home: Path,
        connection: ModelOwnComputerYes,
        tell: Callable[[str, bool], None],
    ) -> None:
        self._onex_home = onex_home
        self._connection = connection
        self._tell = tell
        self._stop: Callable[[], object] | None = None
        self._ending = False
        # No daemon: its model calls would be daemons too, which let_threads_end does not see but
        # Python waits for.
        self.thread = threading.Thread(target=self._hold, name="own-computer")
        self.thread.start()

    def _hold(self) -> None:
        try:
            ended = hold_own_computer(
                self._onex_home,
                self._connection,
                on_change=self._changed,
                begin=self._begin,
                app=True,
            )
            words, failed = how_it_ended(self._onex_home, ended, app=True)
        except ModelOnexError as error:
            words, failed = str(error.message), True
        except Exception as error:
            _LOG.warning("the connection broke: %s", type(error).__name__)
            words, failed = say("own_computer_problem"), True
        self._tell(words, not failed)

    def _begin(
        self, loop: asyncio.AbstractEventLoop, switch: OwnComputerSwitch
    ) -> None:
        self._stop = partial(loop.call_soon_threadsafe, switch.stop)
        if self._ending:
            switch.stop()

    def _changed(self, record: ModelOwnComputerRecord) -> None:
        if record.state is EnumOwnComputerState.CONNECTING:
            return  # the page says it
        ended = record.reason is EnumOwnComputerReason.DISCONNECTED
        self._tell(
            own_computer_words(record, app=True),
            record.state is EnumOwnComputerState.CONNECTED
            or (ended and not still_counted(record)),
        )

    def end(self, seconds: float) -> None:
        """Disconnect, and wait for the cloud to hear of it."""
        self._ending = True
        if self._stop is not None:
            with contextlib.suppress(RuntimeError):  # it has ended already
                self._stop()
        self.thread.join(seconds)


class HandlerSetupOwnComputer:
    """What n does on such a row, and what the row says. One connection at a time, which lasts
    until it is ended here, in another onex, or by closing onex."""

    def __init__(self) -> None:
        self._seen = _NOTHING_SEEN
        self._looking = False
        self._pressed = False
        self._held: _Held | None = None
        self._said = ""
        self._closed = False
        self._look_again: Callable[[], None] | None = None

    @property
    def connected(self) -> bool:
        """Whether this onex holds a connection, or is on its way to one or out of it."""
        return self._held is not None and self._held.thread.is_alive()

    async def handle(
        self,
        request: ModelSetupOwnComputer,
        ask: Callable[[ModalScreen[bool]], Awaitable[bool]],
        say_end: ProtocolSayEnd,
    ) -> None:
        """Disconnect when this computer is connected; else ask, and connect on a yes. A second
        press while the first is at work does nothing."""
        if self._pressed:
            return
        self._pressed = True
        try:
            await self._toggle(request, ask, say_end)
        except ModelOnexError as error:
            say_end(Text(str(error.message)), ok=False)
        except Exception as error:  # whatever is wrong with the files, onex stays open
            _LOG.warning("the saved servers were not read: %s", type(error).__name__)
            if not _is_damage(error):  # the page itself says that the file is damaged
                say_end(Text(await asyncio.to_thread(_unread, error)), ok=False)
        finally:
            self._pressed = False

    async def _toggle(
        self,
        request: ModelSetupOwnComputer,
        ask: Callable[[ModalScreen[bool]], Awaitable[bool]],
        say_end: ProtocolSayEnd,
    ) -> None:
        home = user_config_path().parent
        # Held also while it waits to try the cloud again, when the state is "not connected".
        held = await asyncio.to_thread(OwnComputerRecord(home).held)
        if held != request.disconnect:
            return  # another window was faster: the row says so at the next look, which follows now
        if held:
            mine = self.connected
            words, failed = await asyncio.to_thread(
                partial(end_own_computer, home, app=True)
            )
            # Its own connection has said it already, also when the cloud did not confirm the end.
            if not mine or (failed and words != self._said):
                say_end(Text(words), ok=not failed)
            return
        if self.connected:  # the press before this one has not come as far as the lock
            return
        if not await asyncio.to_thread(signed_in_here, home):
            say_end(Text(say("own_computer_sign_in")), ok=False)
            return
        connection = await self._chosen(request.provider, home, ask)
        if connection is not None:
            self._connect(home, connection, say_end)

    async def _chosen(
        self,
        provider: str,
        home: Path,
        ask: Callable[[ModalScreen[bool]], Awaitable[bool]],
    ) -> ModelOwnComputerYes | None:
        """The connection the person said yes to, now or earlier."""
        saved = await asyncio.to_thread(own_servers)
        models = [(s.name, m) for s in saved if s.kind == provider for m in s.models]
        if not models:  # removed since the page was drawn
            return None
        which = WhichModelScreen(
            [say("own_computer_model", server=s, model=m) for s, m in models]
        )
        if len(models) > 1 and not await ask(which):
            return None
        server, model = models[which.picked]
        choice = await asyncio.to_thread(
            partial(choose_own_computer, home, server=server, model=model)
        )
        agreed = choice.already_agreed or await ask(
            OwnComputerScreen(question=choice.question)
        )
        return choice.connection if agreed else None

    def _connect(
        self, home: Path, connection: ModelOwnComputerYes, say_end: ProtocolSayEnd
    ) -> None:
        loop, context = asyncio.get_running_loop(), copy_context()
        self._said = ""

        def tell(words: str, ok: bool) -> None:
            if self._closed or words == self._said:
                return
            self._said = words
            with contextlib.suppress(RuntimeError):  # onex has just closed
                loop.call_soon_threadsafe(
                    partial(say_end, Text(words), ok=ok), context=context
                )

        self._held = _Held(home, connection, tell)

    # -- the page ----------------------------------------------------------

    def watch(
        self,
        page: ModalScreen[None],
        show: Callable[[], None],
        show_all: Callable[[], None],
    ) -> None:
        """Have ``show`` draw the row again whenever the state changed, for as long as ``page``
        is open, and ``show_all`` the page when the settings file is damaged or readable again."""

        async def look() -> None:
            self._looking = True
            try:
                seen = await asyncio.to_thread(_look, self._seen)
            finally:
                self._looking = False
            before, self._seen = self._seen, seen
            app, panel = page.app, seen.panel()
            if isinstance(app, OnexApp) and (
                panel != before.panel() or (panel and panel != app.settings_damaged)
            ):
                app.settings_damaged = panel
                show_all()
            elif seen != before:
                show()

        def again(opened: bool = False) -> None:
            # Not under a window: each look takes time from the typing there. ``is_current`` is
            # also true for the page that shows through behind a window.
            if (opened or page.is_active) and not self._looking:
                page.run_worker(look(), group="own-computer")

        self._look_again = again
        again(opened=True)
        page.set_interval(
            packaged_contract_value(
                "omnimarket.nodes.node_onex_setup_effect",
                "tui_bounds",
                "own_computer_look_seconds",
            ),
            again,
        )

    def press(self, provider: str | None, page: ModalScreen[None]) -> None:
        """n on the row of ``provider``."""
        app = page.app
        if isinstance(app, OnexApp) and self.offers(provider):

            def say_end(line: Text, *, ok: bool) -> None:
                app.toast(
                    line.plain,
                    "success" if ok else "error",
                    title=say("toast_done" if ok else "toast_failed"),
                )
                if not ok and isinstance(app, OwnComputerApp):
                    app.keep_said(line.plain)

            # Without rows, n ends the connection, whichever row it was made on.
            row = provider if provider in self._seen.rows else _OWN_ROWS[0]
            wanted = ModelSetupOwnComputer.model_validate(
                {"provider": row, "disconnect": self._seen.held}
            )

            async def pressed() -> None:
                await self.handle(wanted, app.push_screen_wait, say_end)
                if self._look_again is not None:
                    self._look_again()

            page.run_worker(pressed(), group="own-computer")

    def offers(self, provider: str | None) -> bool:
        """Whether n connects or disconnects on this provider's row, or on the damaged page."""
        seen = self._seen
        return provider in seen.rows or (seen.held and seen.damaged is not None)

    def hint(self, provider: str, yours: bool) -> str:
        """The words key of the row's bottom line; ``yours`` when it has saved models."""
        if not yours:  # its server was removed while it is connected
            away = self._seen.held and self.offers(provider)
            return "hint_config_held" if away else "hint_config_available"
        if not self.offers(provider):
            return "hint_config_local"
        return "hint_config_disconnect" if self._seen.held else "hint_config_connect"

    def with_state(self, provider: str, details: Text) -> Text:
        """The row's Details, with the sentence of ``onex cloud status`` under them."""
        if not self.offers(provider):
            return details
        title = Text(f"\n\n{say('own_computer_title')}\n", style("muted"))
        return Text.assemble(details, title, (self._seen.words, style("foreground")))

    # -- a cloud task ------------------------------------------------------

    def refusal(self, document: Mapping[str, object], line: str) -> str:
        """Why a cloud task failed: ``line``, or the sentence of the onex CLI when the task needed
        this person's computer. What that computer had to do with it stands after the cause. No
        other advice of the cloud is shown."""
        note = _own_note(document.get("remediation"))
        run = str(document.get("workflow_id") or "")[:8]
        ended = f" {say('cloud_failed_run', run=run)}" if run else ""
        said = f"{note}{ended}" if note else line
        away = _own_note(document.get("own_computer_away"))
        # Ended well but without a text: that sentence would say that an answer came.
        if away is None or document.get("status") == "completed":
            return said
        return f"{said} {away}"

    def with_end(self, words: str, own_computer: str) -> str:
        """The sentence about a sign-out, and after it what became of this computer's connection."""
        return f"{words.rstrip('.')}. {own_computer}" if own_computer else words

    # -- the end of onex ---------------------------------------------------

    def seconds_to_end(self, seconds: int) -> int:
        """How long onex may take to end: ``seconds``, and what ``close`` may wait."""
        return seconds + (_close_seconds() if self.connected else 0)

    async def close(self) -> None:
        """Disconnect what this onex connected."""
        self._closed = True
        if self._held is not None:
            await asyncio.to_thread(self._held.end, _close_seconds())

    def leave(self) -> None:
        """After the last page: say when the cloud did not confirm the end, and do not wait for
        a model that still thinks."""
        if self._held is None:
            return
        # Neither an unreadable connection file nor a closed terminal keeps the threads from their end.
        with contextlib.suppress(ModelOnexError, OSError):
            now = own_computer_state(user_config_path().parent)
            if still_counted(now):
                click.echo(own_computer_words(now))
        let_threads_end(failed=False)


class OwnComputerApp(OnexApp):
    """The onex TUI as far as this connection changes how it closes and what a task says."""

    own_computer: HandlerSetupOwnComputer
    _leave: Callable[[], None] | None = None

    def exit(
        self,
        result: int | None = None,
        return_code: int = 0,
        message: RenderableType | None = None,
    ) -> None:
        """Close onex. A connection ends first, and the screen says so while the cloud is
        still to confirm it."""
        leave = partial(super().exit, result, return_code, message)
        if not self.own_computer.connected:
            leave()
            return
        ending, self._leave = self._leave is not None, leave
        if ending:  # asked for twice: the last one counts
            return

        async def end() -> None:
            await self.own_computer.close()
            if self._leave is not None:
                self._leave()

        with self._context():  # the thread that watches the window knows no app
            self.push_screen(EndingScreen())
            self.run_worker(end(), group="own-computer-end")

    def _end_soon(self) -> None:
        """The window has closed: whatever onex waits for, it ends in time (AC186)."""
        from omnimarket.nodes.node_onex_setup_effect.tui_terminal import end_after

        end_after(self.own_computer.seconds_to_end(_HUNG_UP_SECONDS))
        stop_running()

    def _say_failed(self, document: Mapping[str, object], line: str) -> None:
        """A cloud task failed, for the cause in ``line`` or for this person's computer."""
        said = _printable(self.own_computer.refusal(document, line))
        self._write(Text(f"{tui_design().glyphs.failed} {said}", style=style("error")))
        self.toast(said, "error")

    def keep_said(self, words: str) -> None:
        """In the log of the first page too: a pop-up shows only the beginning at 80 columns."""
        self._write(Text(words, style=style("warning")))

    def _say_away(self, document: Mapping[str, object]) -> None:
        """What this person's own computer had to do with a cloud task that was answered."""
        if note := _own_note(document.get("own_computer_away")):
            self._write(Text(note, style=style("warning")))


def _own_note(said: object) -> str | None:
    """``said``, if it is one of the sentences about a person's own computer."""
    notes = ModelOwnComputerSettings.model_validate({}).task_notes
    return next((note for note in notes.values() if note == said), None)


def _close_seconds() -> int:
    settings = ModelOwnComputerSettings.model_validate({})
    return math.ceil(2 * settings.detach_seconds)


def _is_damage(error: Exception) -> bool:
    settings = _lazy(_SETTINGS_FILE)
    return isinstance(error, settings.LocalSettingsUnreadableError) or (
        isinstance(error, sqlite3.DatabaseError)
        and bool(settings.is_settings_damage(error))
    )


def _unread(error: Exception) -> str:
    """Only a file that another program holds is right again by itself."""
    if isinstance(error, sqlite3.OperationalError) and "locked" in str(error):
        return say("own_computer_unread")
    return servers_unread_words(error, app=True)


def _look(before: _Seen) -> _Seen:
    """Reads this computer, and a key store the person declared for a server saved without a name.
    ``before`` stays where the saved servers cannot be read now."""
    home = user_config_path().parent
    server: str | None = None
    try:
        now, held = own_computer_state(home), OwnComputerRecord(home).held()
        words, server = own_computer_words(now, app=True), now.server
    except ModelOnexError as error:  # nobody can read the connection file
        words, held = str(error.message), False
    settings = ModelOwnComputerSettings.model_validate({})
    if not held and run_environment()[0] not in settings.environments:
        return _NOTHING_SEEN
    rows, there, damaged = frozenset[str](), False, None
    try:
        saved = [one for one in own_servers() if one.models]
        rows = frozenset(one.kind for one in saved)
        there = any(one.name == server for one in saved)
    except ModelOnexError as error:  # the models page says what is wrong with them
        _LOG.warning("the saved servers could not be read: %s", type(error).__name__)
    except Exception as error:  # whatever is wrong with the files, onex stays open
        if _is_damage(error):
            store = _lazy(_BYOK_STORE).LocalByokCredentialStore()
            damaged = _lazy(_SETTINGS_FILE).settings_unreadable_words(store.db_path)
        else:  # another program holds the file, or nobody can read it now
            rows, damaged = before.rows, before.damaged
            there = bool(rows)
    if held and not there:
        # It lives on without its saved server: any own row can end it.
        rows = frozenset(_OWN_ROWS)
    return _Seen(rows, held, words, damaged)
