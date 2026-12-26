# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The window /privacy of the onex TUI: what leaves this computer, and the one switch that
keeps every task on models that the person runs (OMN-26620 AC220)."""

from __future__ import annotations

from functools import partial
from typing import cast
from urllib.parse import urlsplit

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static
from textual.worker import Worker

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.handlers.update_record import chosen
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard import onex_root
from omnimarket.nodes.node_onex_setup_effect.cli_shell import SettingRow
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    on_daemon_thread,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.privacy_facts import (
    HistoryPlaces,
    TaskPlace,
    history_places,
    task_servers,
)
from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _LOG,
    _provider_at,
    _say,
    _tab_hint,
)
from omnimarket.nodes.node_onex_setup_effect.tui_tabs import KeysScreen, _TabbedScreen

_ROWS = ("tasks", "files", "keys", "history", "updates")


def _listed(names: tuple[str, ...]) -> str:
    """``names`` as a sentence has them: "A", "A and B", "A, B and C"."""
    *before, last = names
    if not before:
        return last
    return _say("privacy_and", some=", ".join(before), last=last)


def _tasks(servers: tuple[TaskPlace, ...], cloud: str, *, only_own: bool) -> str:
    """The row that says where a task can go. ``cloud`` names OmniNode Cloud while a task
    can go there, which the rule for own models ends."""
    asked = [server for server in servers if server.own or not only_own]
    names = [cloud] if cloud else []
    names += [server.name for server in asked if server.place == "outside"]
    in_network = any(server.place == "network" for server in asked)
    if names:
        if in_network:
            names.append(_say("privacy_network"))
        return _say("privacy_tasks_out", places=_listed(tuple(dict.fromkeys(names))))
    if not asked:
        return _say("privacy_tasks_no_own" if servers else "privacy_tasks_no_model")
    return _say("privacy_tasks_network" if in_network else "privacy_tasks_here")


def _history(where: HistoryPlaces, cloud: str) -> str:
    said = [_say("privacy_history", folders=_listed(where.folders))]
    if where.chosen_folder:
        said.append(_say("privacy_history_chosen", folder=where.chosen_folder))
    if where.message_server:
        said.append(_say("privacy_history_events", server=where.message_server))
    if cloud or where.cloud:
        said.append(_say("privacy_history_cloud"))
    return " ".join(said)


def _updates() -> str:
    """The row that says when onex looks for a new version, and which addresses it asks."""
    index, files = (
        urlsplit(service_endpoint_url(f"pypi.{name}")).hostname
        for name in ("base_url", "files_origin_url")
    )
    when = chosen(onex_root()) or "tell"
    asked = _say(f"privacy_updates_{when}", index=index, files=files)
    return _say("privacy_updates", asked=asked)


class PrivacyScreen(ModalScreen[None]):
    """/privacy: every row is read from the setup when the window opens."""

    CSS = """
    PrivacyScreen { align: center middle; }
    #pboard { width: 78; max-width: 96%; height: auto; max-height: 100%; border: round $primary; border-title-color: $primary; border-title-style: bold; padding: 1 2; background: $background; }
    #prows { height: auto; max-height: 100%; }
    #prows SettingRow { margin-bottom: 1; }
    #pstate { height: auto; margin-bottom: 1; }
    #privacy-only { width: auto; min-width: 12; height: 3; border: round $border; padding: 0 1; background: transparent; color: $foreground; text-style: none; }
    #privacy-only:focus { border: round $primary; color: $primary; text-style: bold; background: transparent; }
    #privacy-only:hover { border: round $accent; background: transparent; }
    PrivacyScreen.-short #pboard { padding: 0 2; }
    PrivacyScreen.-short #prows SettingRow { margin-bottom: 0; }
    PrivacyScreen.-short #pstate { margin: 1 0 0 0; }
    """
    BINDINGS = [
        Binding("escape", "close", show=False),
        Binding("question_mark", "keys", show=False),
        Binding("pagedown", "scroll(1)", show=False),
        Binding("pageup", "scroll(-1)", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        #: The rule in force: "local", "free" or none.
        self._rule: str | None = None
        #: What a task can be sent to; None until it is read, or when it cannot be.
        self._servers: tuple[TaskPlace, ...] | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="pboard") as board:
            board.border_title = _say("privacy_title")
            with VerticalScroll(id="prows", can_focus=False):
                for name in _ROWS:
                    yield SettingRow(id=f"p{name}")
            yield Static("", id="pstate")
            # Its words depend on the rule: no key reaches it before that is read.
            yield Button(_say("privacy_turn_on"), id="privacy-only", disabled=True)
            yield Static(_tab_hint("hint_privacy"), id="pkeyline")

    def on_mount(self) -> None:
        self.on_resize()
        self._row("tasks", _say("privacy_tasks_reading"))
        self._row("files", _say("privacy_files"))
        self._row("keys", _say("privacy_keys_kept"))
        self._row("updates", _updates())
        _: Worker[None] = self.run_worker(self._read, exclusive=True, group="privacy")

    def on_resize(self) -> None:
        self.set_class(self.app.size.height < _TabbedScreen.SHORT_HEIGHT, "-short")

    def action_close(self) -> None:
        self.dismiss(None)

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="privacy"))

    def action_scroll(self, pages: int) -> None:
        rows = self.query_one("#prows", VerticalScroll)
        (rows.scroll_page_down if pages > 0 else rows.scroll_page_up)(animate=False)

    @property
    def _onex(self) -> OnexApp:
        return cast("OnexApp", self.app)

    def _row(self, name: str, said: str) -> None:
        self.query_one(f"#p{name}", SettingRow).update(said)

    async def _read(self) -> None:
        """The rule and the folders first, they are at hand; then the models."""
        self._rule, where = await on_daemon_thread(_rule_and_history)
        self._row("history", _history(where, self._onex.cloud_in_use()))
        self._show_switch()
        button = self.query_one("#privacy-only", Button)
        button.disabled = False
        button.focus()
        try:
            read = await self._onex.load_selection()
            if not read.complete:
                raise RuntimeError("the models were read in part only")
            self._servers = await on_daemon_thread(
                partial(task_servers, read.entries, provider_at=_provider_at)
            )
        except Exception as error:  # said on the page, its cause in the log
            _LOG.warning("the models for /privacy: %s", error, exc_info=True)
            self._row("tasks", _say("privacy_tasks_unread"))
            return
        self._show_tasks()
        self._show_switch()

    def _show_tasks(self) -> None:
        if self._servers is not None:
            cloud = self._onex.cloud_in_use()
            only_own = self._rule == "local"
            self._row("tasks", _tasks(self._servers, cloud, only_own=only_own))

    def _show_switch(self) -> None:
        only_own = self._rule == "local"
        state = {"local": "privacy_only_on", "free": "privacy_only_free"}.get(
            self._rule or "", "privacy_only_off"
        )
        read = self._servers is not None
        if only_own and read and not any(server.own for server in self._servers or ()):
            state = "privacy_only_none"
        self.query_one("#pstate", Static).update(Text(_say(state)))
        button = self.query_one("#privacy-only", Button)
        button.label = _say("privacy_turn_off" if only_own else "privacy_turn_on")
        # A new label repaints only: without a layout the button can keep the width of
        # the old words and cut the longer ones.
        button.refresh(layout=True)

    @on(Button.Pressed, "#privacy-only")
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        turn = partial(self._switch, self._rule != "local")
        _: Worker[None] = self.run_worker(turn, exclusive=True, group="privacy-switch")

    async def _switch(self, on_: bool) -> None:
        """Keep every task on the person's own models, or end that."""
        try:
            self._rule = await on_daemon_thread(partial(_keep_to_own_models, on_))
        except OSError as error:
            _LOG.warning("the rule for own models: %s", error, exc_info=True)
            self._onex.toast(_say("privacy_not_kept"), "error")
            return
        if on_:
            self._onex.leave_cloud()
        done = "privacy_done_on" if on_ else "privacy_done_off"
        said = _say("privacy_done_free" if self._rule == "free" else done)
        if self._onex.busy():
            said += " " + _say("privacy_done_running")
        self._onex.toast(said, "success")
        self._show_tasks()
        self._show_switch()


def _rule_and_history() -> tuple[str | None, HistoryPlaces]:
    # Loaded on use: the onex TUI starts without the store of the models and of the events.
    from omnimarket.handlers.model_scope_record import read_model_scope
    from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
        HandlerEventEmitEffect,
        event_folder,
    )

    events, private = event_folder()
    return read_model_scope(), history_places(
        events,
        events_private=private,
        message_server=HandlerEventEmitEffect.message_server(),
    )


def _keep_to_own_models(on_: bool) -> str | None:
    """Turn the rule on or off; the rule that is in force then."""
    from omnimarket.handlers.model_scope_record import (
        keep_to_own_models,
        read_model_scope,
    )

    keep_to_own_models(on_)
    return read_model_scope()
