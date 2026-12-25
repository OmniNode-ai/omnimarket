# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Docker and Dashboard pages of the onex TUI, and its small windows that ask a question."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Mapping
from datetime import datetime
from functools import partial
from typing import cast
from urllib.parse import urlparse

from omnibase_core.cli.cli_user_config import user_config_path
from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static
from textual.worker import Worker

from omnimarket.enums.enum_dashboard_start_fault import (
    UPDATING_LOCAL_DATA,
    is_dashboard_sentence,
)
from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import run_environment
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import keys_line
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import SlowJob
from omnimarket.nodes.node_onex_setup_effect.cli_shell import HintLine, Panel
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import (
    DOCKER_STARTING,
    STATE_RUNNING,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.dashboard_updating import (
    dashboard_updating,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    on_daemon_thread,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.system_programs import open_page
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _DOCKER_ACTIVE,
    _DOCKER_POLL_S,
    _LOG,
    ModelTuiSelection,
    _last_json_object,
    _last_line,
    _say,
    _slow_job,
    _tab_hint,
    _when_words,
)
from omnimarket.nodes.node_onex_setup_effect.tui_output import _cloud_panel
from omnimarket.nodes.node_onex_setup_effect.tui_tabs import (
    KeyScreen,
    KeysScreen,
    _TabbedScreen,
    _when_built,
)


class DockerPanel(Panel):
    def on_mount(self) -> None:
        self.styles.padding = tui_design().docker.panel_padding


class StopStackScreen(ModalScreen[str]):
    """The one question before the self-hosted stack stops (OMN-26620 AC40);
    Cancel holds the keyboard, so Enter on a slip keeps it running."""

    CSS = """
    StopStackScreen { align: center middle; background: $background 60%; }
    StopStackScreen #stop-box { width: 60; max-width: 100%; height: auto; border: round $warning; border-title-color: $warning; border-title-style: bold; padding: 1 2; background: $panel; }
    StopStackScreen #stop-question { height: auto; }
    StopStackScreen #stop-buttons { height: 1; margin-top: 1; align-horizontal: right; }
    StopStackScreen #stop-buttons Button { height: 1; min-width: 10; border: none; margin: 0 0 0 2; }
    """
    BINDINGS = [
        Binding("escape", "keep", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        # ? works in every window, dialogs too (A23 f4, item 1).
        self.app.push_screen(KeysScreen(page="docker"))

    def __init__(self, others: list[str] | None = None) -> None:
        super().__init__()
        #: The running containers that are not the stack's own (AC160).
        self._others = others

    def compose(self) -> ComposeResult:
        with Vertical(id="stop-box"):
            from omnimarket.nodes.node_onex_setup_effect import cli_stack

            quits = cli_stack.docker_can_quit()
            yield Static(_say("docker_stop_question"), id="stop-question")
            # Amendment 24 (AC160): quitting Docker is a choice that says what it stops;
            # on Linux onex runs nothing and names the command.
            note = (
                cli_stack.quit_warning(self._others, question=False)
                if quits
                else _say("stack_docker_quit_linux")
            )
            yield Static(Text(note, style=_style("muted")), id="stop-docker-note")
            with Horizontal(id="stop-buttons"):
                yield Button(_say("button_cancel"), id="stop-cancel")
                yield Button(_say("button_stop"), id="stop-yes")
                if quits:
                    yield Button(_say("button_quit_docker"), id="stop-docker")

    def on_mount(self) -> None:
        self.query_one("#stop-box").border_title = _say("docker_stop_title")
        self.query_one("#stop-cancel", Button).focus()

    def action_keep(self) -> None:
        self.dismiss("")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        # The choice: "" keeps the stack, "stop" stops it, "docker" quits Docker too.
        self.dismiss(
            {"stop-yes": "stop", "stop-docker": "docker"}.get(event.button.id or "", "")
        )


class _ResetWord(Input):
    """The reset window's typed word: ? opens the keys page, as in every window
    (AC166). The word to type, reset, never needs a ?."""

    def check_consume_key(self, key: str, character: str | None) -> bool:
        if key == "question_mark":
            return False
        return super().check_consume_key(key, character)


class ResetStackScreen(ModalScreen[bool]):
    """Remove the stack's data (OMN-26620 AC163): only the exact typed word
    removes it; anything else, or Esc, keeps it."""

    CSS = """
    ResetStackScreen { align: center middle; background: $background 60%; }
    ResetStackScreen #reset-box { width: 64; max-width: 100%; height: auto; border: round $error; border-title-color: $error; border-title-style: bold; padding: 1 2; background: $panel; }
    ResetStackScreen #reset-question, ResetStackScreen #reset-hint { height: auto; }
    ResetStackScreen #reset-hint { margin-top: 1; }
    ResetStackScreen #reset-word { margin-top: 1; }
    """
    BINDINGS = [
        Binding("escape", "keep", show=False),
        Binding("question_mark", "keys", priority=True, show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="docker"))

    def compose(self) -> ComposeResult:
        with Vertical(id="reset-box"):
            yield Static(_say("stack_reset_warning"), id="reset-question")
            yield Static(
                Text(_say("docker_reset_say"), style=_style("muted")), id="reset-hint"
            )
            yield _ResetWord(id="reset-word")

    def on_mount(self) -> None:
        self.query_one("#reset-box").border_title = _say("docker_reset_title")
        self.query_one("#reset-word", Input).focus()

    def action_keep(self) -> None:
        self.dismiss(False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        from omnimarket.nodes.node_onex_setup_effect.cli_stack import RESET_WORD

        self.dismiss(event.value == RESET_WORD)


class StackLogScreen(ModalScreen[None]):
    """Each service's recent log lines, through `onex stack logs` (OMN-26620 AC162)."""

    CSS = """
    StackLogScreen { align: center top; padding-top: 1; background: $background; }
    StackLogScreen #service-logs { width: 90%; max-width: 110; height: 1fr; margin-bottom: 1; border: round $border; border-title-color: $accent; padding: 0 1; }
    StackLogScreen #service-logs-text { height: auto; }
    """
    BINDINGS = [
        Binding("escape", "close", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="service-logs"):
            yield Static("", id="service-logs-text")

    def on_mount(self) -> None:
        self.query_one("#service-logs").border_title = _say("docker_logs_title")
        self.run_worker(self._read(), group="service-logs", exclusive=True)

    async def _read(self) -> None:
        from omnimarket.nodes.node_onboarding_clean_vm_walk_effect.handlers.receipt_redaction import (
            redact,
        )

        app = cast(OnexApp, self.app)
        code, out = await app.docker_logs()
        shown = Text()
        if code:
            shown.append(_say("docker_logs_failed"), style=_style("muted"))
        else:
            names = set(tui_design().docker.names.values())
            for line in redact(Text.from_ansi(out).plain).strip().splitlines():
                if shown:
                    shown.append("\n")
                shown.append(line, style=_style("accent") if line in names else None)
        with contextlib.suppress(NoMatches):
            self.query_one("#service-logs-text", Static).update(shown)

    def action_close(self) -> None:
        self.dismiss(None)

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="docker"))


class _AnswerKey(Static):
    """One clickable answer in a terminal-style prompt line, drawn as plain text
    (square brackets stay as they are written)."""

    def __init__(
        self,
        label: str,
        *,
        answer: bool,
        id: str,
        classes: str = "",
    ) -> None:
        super().__init__(label, markup=False, id=id, classes=classes)
        self.answer = answer

    def on_click(self) -> None:
        screen = self.screen
        if isinstance(screen, ModalScreen):
            screen.dismiss(self.answer)


class UpdateScreen(ModalScreen[bool]):
    """/update's question as one terminal line (OMN-25070 AC33, the approved
    mock-up): "Update to onex X? [Y/n]". Enter or y updates, as [Y/n] does;
    n or Esc changes nothing."""

    CSS = """
    UpdateScreen { align: left bottom; background: $background 0%; }
    UpdateScreen #update-row { width: 100%; height: 3; padding: 1 2; background: $panel; layout: horizontal; }
    UpdateScreen #update-row Static { width: auto; height: 1; }
    UpdateScreen #update-row .default { text-style: bold; color: $primary; }
    """
    BINDINGS = [
        Binding("escape", "not_now", show=False),
        Binding("n", "not_now", show=False),
        Binding("y", "update", show=False),
        Binding("enter", "update", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        # ? works in every window, dialogs too (A23 f4, item 1).
        self.app.push_screen(KeysScreen(page="main"))

    def __init__(self, version: str) -> None:
        super().__init__()
        self._version = version

    def compose(self) -> ComposeResult:
        with Horizontal(id="update-row"):
            yield Static(_say("update_question", version=self._version), markup=False)
            yield _AnswerKey(
                _say("update_key_yes"), answer=True, id="update-yes", classes="default"
            )
            yield _AnswerKey(_say("update_key_no"), answer=False, id="update-no")
            yield Static(_say("update_key_close"), markup=False)

    def action_not_now(self) -> None:
        self.dismiss(False)

    def action_update(self) -> None:
        self.dismiss(True)


class RestartScreen(ModalScreen[bool]):
    """After /update, as one line (OMN-25070 AC33, the approved mock-up):
    "Restart onex to use it.  [R] Restart now  [L] Later". Enter or r starts
    the updated onex in this terminal; l or Esc keeps this one open."""

    CSS = """
    RestartScreen { align: left bottom; background: $background 0%; }
    RestartScreen #restart-row { width: 100%; height: 3; padding: 1 2; background: $panel; layout: horizontal; }
    RestartScreen #restart-row Static { width: auto; height: 1; }
    RestartScreen #restart-row .default { text-style: bold; }
    RestartScreen #restart-row .other { color: $text-muted; }
    RestartScreen #restart-now, RestartScreen #restart-later { margin-left: 2; }
    """
    BINDINGS = [
        Binding("escape", "later", show=False),
        Binding("l", "later", show=False),
        Binding("r", "restart", show=False),
        Binding("enter", "restart", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        # ? works in every window, dialogs too (A23 f4, item 1).
        self.app.push_screen(KeysScreen(page="main"))

    def compose(self) -> ComposeResult:
        with Horizontal(id="restart-row"):
            yield Static(_say("update_restart"), markup=False)
            yield _AnswerKey(
                _say("update_restart_now"),
                answer=True,
                id="restart-now",
                classes="default",
            )
            yield _AnswerKey(
                _say("update_restart_later"),
                answer=False,
                id="restart-later",
                classes="other",
            )

    def action_later(self) -> None:
        self.dismiss(False)

    def action_restart(self) -> None:
        self.dismiss(True)


def update_bar_renderable(percent: int, doing: str = "", width: int = 30) -> Text:
    """The installer's bar in the TUI's colours: done in primary, the rest muted. Below
    it stands what the update does right now."""
    cell = _say("update_bar_cell")
    filled = max(0, min(100, percent)) * width // 100
    bar = Text(cell * filled, style=_style("primary"))
    bar.append(cell * (width - filled), style=_style("muted"))
    bar.append(_say("update_bar_label", percent=percent), style=_style("primary"))
    if doing:
        bar.append("\n" + _say("job_stoppable", job=doing), style=_style("muted"))
    return bar


class QuitWhileBusyScreen(ModalScreen[bool]):
    """Ctrl+C while a page's work runs (OMN-26620 AC39): stop it and quit, or
    keep working. Keep working holds the keyboard, so Enter on a slip quits
    nothing."""

    CSS = """
    QuitWhileBusyScreen { align: center middle; background: $background 60%; }
    QuitWhileBusyScreen #quit-box { width: 60; max-width: 100%; height: auto; border: round $warning; border-title-color: $warning; border-title-style: bold; padding: 1 2; background: $panel; }
    QuitWhileBusyScreen #quit-question { height: auto; }
    QuitWhileBusyScreen #quit-buttons { height: 1; margin-top: 1; align-horizontal: right; }
    QuitWhileBusyScreen #quit-buttons Button { height: 1; min-width: 10; border: none; margin: 0 0 0 2; }
    """
    BINDINGS = [
        Binding("escape", "keep", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        # ? works in every window, dialogs too (A23 f4, item 1).
        self.app.push_screen(KeysScreen(page="main"))

    def compose(self) -> ComposeResult:
        with Vertical(id="quit-box"):
            yield Static(_say("quit_busy_question"), id="quit-question")
            with Horizontal(id="quit-buttons"):
                yield Button(_say("quit_busy_keep"), id="quit-keep")
                yield Button(_say("quit_busy_yes"), id="quit-yes")

    def on_mount(self) -> None:
        self.query_one("#quit-box").border_title = _say("quit_busy_title")
        self.query_one("#quit-keep", Button).focus()

    def action_keep(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        quit_now = event.button.id == "quit-yes"
        if quit_now:  # before the close: the app ends only after it
            for screen in self.app.screen_stack:
                if isinstance(screen, KeyScreen):
                    screen.forget_save()
        self.dismiss(quit_now)


class DockerLogScreen(ModalScreen[None]):
    """The last start output, kept for this app session."""

    CSS = """
    DockerLogScreen { align: center top; padding-top: 1; background: $background; }
    #docker-log { width: 90%; max-width: 110; height: 1fr; margin-bottom: 1; }
    #docker-log-output { height: 1fr; }
    """
    BINDINGS = [
        Binding("escape", "close", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def __init__(self, output: str, note: str = "") -> None:
        super().__init__()
        self.output = output
        self.note = note

    def body(self) -> Text:
        """onex's summary of the last start first, then docker's own lines
        under their own heading (operator ruling 2026-12-07, OMN-26620)."""
        from omnimarket.nodes.node_onex_setup_effect.cli_stack import (
            log_screen_parts,
        )

        if not self.output.strip():
            return Text(_say("docker_log_empty"), style=_style("muted"))
        summary, raw, total = log_screen_parts(self.output, self.note)
        shown = Text()
        shown.append(_say("docker_log_summary"), style=_style("primary", "bold"))
        shown.append("\n")
        shown.append("\n".join(summary))
        if raw:
            shown.append("\n\n")
            shown.append(_say("docker_log_raw"), style=_style("primary", "bold"))
            shown.append("\n")
            if total > len(raw):
                shown.append(
                    _say("docker_log_cut", shown=len(raw), total=total),
                    style=_style("muted"),
                )
                shown.append("\n")
            shown.append("\n".join(raw), style=_style("muted"))
        return shown

    def compose(self) -> ComposeResult:
        with (
            DockerPanel(_say("docker_log_title"), id="docker-log"),
            VerticalScroll(id="docker-log-output"),
        ):
            yield Static(self.body())
        yield HintLine(_tab_hint("docker_log_hint"))

    def action_close(self) -> None:
        self.dismiss(None)

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="docker"))


class DockerScreen(_TabbedScreen[None]):
    """Read and control the optional self-hosted stack."""

    TAB = "docker"
    PAIR = "#dockerbox"
    NOTE = "#xnote"
    PROBLEM = "docker_unreadable"
    NOTE_FOLDS = True

    CSS = """
    /* The two panels fit their content and end on one row (2026-12-05). */
    DockerScreen.-shelled #dockerbox { padding: 1 0 1 1; layout: grid; grid-size: 2; grid-columns: 6fr 5fr; grid-rows: auto; grid-gutter: 0 1; height: auto; }
    #docker-stack { height: 100%; overflow-y: auto; }
    #docker-about { height: 100%; }
    #xstate, #xnote, #docker-services, #docker-action, #docker-steps { height: auto; }
    #docker-steps Static { height: 1; }
    #docker-services, #docker-action { margin-top: 1; }
    #docker-last, #docker-engine { height: auto; margin-top: 1; }
    """
    BINDINGS = [
        Binding("escape", "cancel", _say("button_cancel")),
        Binding("r", "refresh_stack", show=False),
        Binding("s", "toggle_stack", _say("button_start"), show=False),
        Binding("enter", "show_log", _say("docker_log_title"), show=False),
        # Amendment 24: ctrl+r restarts (t tests a model elsewhere); delete keeps its
        # meaning everywhere, remove: here the stack's data (AC29).
        Binding("ctrl+r", "restart_stack", show=False),
        Binding("l", "service_logs", show=False),
        Binding("delete", "remove", show=False),
    ]

    def __init__(self, selection: ModelTuiSelection) -> None:
        super().__init__()
        self._selection = selection
        self._up = False
        self._services: tuple[tuple[str, str], ...] = ()

    def compose(self) -> ComposeResult:
        with Horizontal(id="dockerbox"):
            with DockerPanel(tui_design().docker.title, id="docker-stack"):
                yield Static("", id="xstate")
                with Vertical(id="docker-steps"):
                    for at in range(3):
                        yield Static("", id=f"docker-step-{at}")
                yield Static("", id="docker-services")
                yield Static("", id="docker-action")
                yield Static("", id="xnote")
                yield Static("", id="docker-last")
            with DockerPanel(_say("docker_about_title"), id="docker-about"):
                yield Static(Text(_say("docker_about")))
                yield Static("", id="docker-engine")

    def on_mount(self) -> None:
        self.query_one("#xnote").display = False
        self.query_one("#docker-steps").display = False
        self.action_refresh_stack()
        # The screen follows Docker by itself: no leaving and re-entering (OMN-27473 AC3).
        self.set_interval(_DOCKER_POLL_S, self._follow_docker)

    def _follow_docker(self) -> None:
        if not self._busy and self.is_current:
            self.run_worker(self._read_state(), group="docker-state", exclusive=True)

    def action_refresh_stack(self) -> None:
        if not self._busy:
            self._note("")
            self.run_worker(self._read_state(), group="docker-state", exclusive=True)

    async def _read_state(self) -> None:
        app = cast(OnexApp, self.app)
        rows = await app.docker_state()
        with contextlib.suppress(NoMatches):  # the user left this tab while it was read
            self._show_stack(app, rows)

    def _show_stack(self, app: OnexApp, rows: tuple[tuple[str, str], ...]) -> None:
        self._up = any(state in _DOCKER_ACTIVE for _, state in rows)
        self.show_hint()
        problem = app.docker_problem
        states = {state for _, state in rows}
        if problem:
            head = _say("docker_problem", reason=_say(problem).replace(". ", ".\n", 1))
            colour = "warning"
        elif self._up and states.intersection({"paused", "unhealthy", "exited"}):
            head, colour = _say("docker_impaired"), "warning"
        elif DOCKER_STARTING in states:
            head, colour = _say("docker_starting"), "warning"
        elif STATE_RUNNING in states:
            head, colour = _say("docker_running"), "success"
            if app.docker_since is not None:
                head = _say("docker_running_since", time=f"{app.docker_since:%H:%M}")
        else:
            head, colour = _say("docker_stopped"), "muted"
        self.query_one("#xstate", Static).update(
            Text(head, style=_style(colour, "bold"))
        )
        services = self.query_one("#docker-services", Static)
        services.display = not problem
        self._services = rows
        if not problem:
            self.call_after_refresh(self._show_services)
        # The key line already says s start or s stop (operator 2026-12-05).
        self.query_one("#docker-action", Static).display = False
        self._show_engine(problem)
        self._show_last(app.docker_log, app.docker_note)
        self._drop_settled_start_note()

    def _drop_settled_start_note(self) -> None:
        """Start's note says the stack is starting; once a read shows every
        service ready it is no longer true, so it goes (OMN-26689, the AC6 live
        run of 2026-12-15 showed it under two Ready rows)."""
        app = cast(OnexApp, self.app)
        started = " ".join(tui_design().docker.started.split())
        # The app's start note, not this page's: a page opened again during
        # startup never showed it, but its Last start panel says it.
        if not self._services or " ".join(app.docker_note.split()) != started:
            return
        # Every row the page draws: the design's services, one missing from the
        # read as Stopped, and any other service read (review 2026-12-15).
        states = dict.fromkeys(tui_design().docker.names, "exited")
        states.update(self._services)
        if not all(state == STATE_RUNNING for state in states.values()):
            return
        app.docker_start_settled = True
        if " ".join(self._noted.split()) == started:
            self._note("")
        else:
            self._fold_last()

    #: Lines of the last start shown under the services; enter shows them all.
    _LAST_LINES = 8

    def _show_engine(self, problem: str | None) -> None:
        """Whether Docker answered: said only when the read can tell."""
        key, role = {
            None: ("docker_engine_ok", "success"),
            "docker_unavailable": ("docker_engine_off", "warning"),
            "docker_permission": ("docker_engine_denied", "warning"),
            "docker_missing": ("docker_engine_missing", "warning"),
        }.get(problem, ("", ""))
        engine = self.query_one("#docker-engine", Static)
        engine.display = bool(key)
        if key:
            engine.update(Text(_say(key), style=_style(role)))

    def _show_last(self, log: str, note: str = "") -> None:
        """The end of this session's last start in onex's words, or that there
        was none."""
        from omnimarket.nodes.node_onex_setup_effect.cli_stack import (
            plain_start_lines,
        )

        lines = plain_start_lines(log, note)
        shown = Text()
        shown.append(_say("docker_last_start"), style=_style("primary", "bold"))
        shown.append("\n")
        shown.append(
            "\n".join(lines[-self._LAST_LINES :]) or _say("docker_last_none"),
            style=_style("muted"),
        )
        self.query_one("#docker-last", Static).update(shown)
        self._last_shown = tuple(lines[-self._LAST_LINES :])
        self._fold_last()

    #: The page's note and the last start's lines, as last shown.
    _noted = ""
    _last_shown: tuple[str, ...] = ()

    def _put_note(self, widget: Static, line: Text | str) -> None:
        super()._put_note(widget, line)
        self._noted = (line.plain if isinstance(line, Text) else str(line)).strip()
        self._fold_last()

    def _fold_last(self) -> None:
        """The last start is not said twice: when the start's outcome already
        says its one line (a failed start's cause), the last start folds."""
        with contextlib.suppress(NoMatches):
            # A specific start failure is more useful than a failed status read.
            # Refresh and re-entry clear the note but retain the Last start panel.
            app = cast(OnexApp, self.app)
            reason = app.docker_start_reason
            self.query_one("#xstate", Static).display = not (
                app.docker_problem
                and reason
                and (self._noted == reason or reason in self._last_shown)
            )
            started = " ".join(tui_design().docker.started.split())
            self.query_one("#docker-last", Static).display = not (
                (self._noted and self._last_shown == (self._noted,))
                # A start whose only line was its note, since seen ready: the
                # panel would say the stack is starting under Ready rows.
                or (
                    app.docker_start_settled
                    and tuple(" ".join(line.split()) for line in self._last_shown)
                    == (started,)
                )
            )

    def on_resize(self) -> None:
        super().on_resize()
        self.call_after_refresh(self._show_services)

    def _show_services(self) -> None:
        services = self.query_one("#docker-services", Static)
        if not services.display or not services.content_size.width:
            return
        names = tui_design().docker.names
        words = tui_design().words
        states = dict.fromkeys(names, "exited")
        states.update(self._services)
        rows: list[tuple[str, str, str, str]] = []
        for raw, state in states.items():
            key, colour = {
                STATE_RUNNING: ("docker_ready", "success"),
                "exited": ("docker_stopped", "muted"),
                "unhealthy": ("docker_unhealthy", "warning"),
                "paused": ("docker_paused", "warning"),
                DOCKER_STARTING: ("docker_starting", "warning"),
            }.get(state, ("docker_not_tested", "warning"))
            name = names.get(raw, raw[:1].upper() + raw[1:])
            rows.append((name, _say(key), colour, words.get(f"docker_use_{raw}", "")))
        width = max(cell_len(name) for name, *_ in rows)
        status_width = max(cell_len(status) for _, status, *_ in rows)
        room = services.content_size.width
        shown = Text()
        for name, status, colour, use in rows:
            if shown:
                shown.append("\n")
            if width + 2 + cell_len(status) > room:
                shown.append(name + "\n")
            else:
                shown.append(name + " " * (width - cell_len(name) + 2))
            shown.append(status, style=_style(colour))
            # What the service keeps, in a third column when the row has room.
            if use and width + 2 + status_width + 3 + cell_len(use) <= room:
                shown.append(" " * (status_width - cell_len(status) + 3))
                shown.append(use, style=_style("muted"))
        services.update(shown)

    def has_rows(self) -> bool:
        """No list here: the panels fit their content (screen review R1-13)."""
        return False

    def hint_key(self) -> str:
        return "hint_docker_running" if self._up else "hint_docker_stopped"

    def _show_selection(self) -> None:
        """Redraw the services when the tab shell finishes refreshing."""
        self.call_after_refresh(self._show_services)

    def action_toggle_stack(self) -> None:
        if self._busy:
            return
        self._busy = True

        async def toggle() -> None:
            app = cast(OnexApp, self.app)
            try:
                self.workers.cancel_group(self, "docker-state")
                # The stack may have changed externally since this page opened.
                await self._read_state()
                # Docker not running is no stop here: `onex stack start` starts it
                # first on macOS and names the command elsewhere (amendment 24, AC159).
                choice = ""
                if self._up:
                    # Stopping asks first (AC40); Cancel holds the keyboard.
                    from omnimarket.nodes.node_onex_setup_effect import cli_stack

                    others = (
                        await asyncio.to_thread(cli_stack.other_containers)
                        if cli_stack.docker_can_quit()
                        else None
                    )
                    choice = await app.push_screen_wait(StopStackScreen(others))
                    if not choice:
                        return
                stopping = self._up
                self._note("")
                slow = self._step(1, stopping=stopping)
                try:
                    result = await (
                        app.docker_stop(quit_docker=choice == "docker")
                        if stopping
                        else app.docker_start()
                    )
                    slow.stop()
                    slow = self._step(2, stopping=stopping)
                    await self._read_state()
                finally:
                    slow.stop()
                    with contextlib.suppress(NoMatches):
                        self.query_one("#docker-steps").display = False
                self._note(result)
                self._drop_settled_start_note()
            except Exception as error:
                self._problem(error)
            finally:
                self._busy = False

        self.run_worker(toggle(), group="docker-action")

    def _step(self, current: int, *, stopping: bool) -> SlowJob:
        """The start or stop as a list of steps, the ``current`` one running."""
        verb = "stop" if stopping else "start"
        names = ("check", verb, "read")
        glyphs = tui_design().glyphs
        for at, name in enumerate(names):
            words = _say(f"docker_step_{name}")
            if at != current:
                mark = glyphs.done if at < current else glyphs.unchanged
                words = f"{mark} {words}"
            self.query_one(f"#docker-step-{at}", Static).update(words)
        self.query_one("#docker-steps").display = True
        return _slow_job(
            self,
            f"job_docker_{verb}",
            lambda: self.query_one(f"#docker-step-{current}", Static),
        )

    def action_show_log(self) -> None:
        app = cast(OnexApp, self.app)
        self.app.push_screen(DockerLogScreen(app.docker_log, app.docker_note))

    def action_service_logs(self) -> None:
        self.app.push_screen(StackLogScreen())

    def action_restart_stack(self) -> None:
        self._stack_action("restart")

    def action_remove(self) -> None:
        if self._busy:
            return

        async def ask() -> None:
            if await cast(OnexApp, self.app).push_screen_wait(ResetStackScreen()):
                self._stack_action("reset")

        self.run_worker(ask(), group="docker-ask")

    def _stack_action(self, name: str) -> None:
        """Restart or reset through `onex stack` (AC161), its outcome in onex's words."""
        if self._busy:
            return
        self._busy = True

        async def act() -> None:
            app = cast(OnexApp, self.app)
            try:
                self.workers.cancel_group(self, "docker-state")
                self._note("")
                slow = _slow_job(
                    self,
                    f"job_docker_{name}",
                    lambda: self.query_one("#docker-action", Static),
                )
                try:
                    result = await app.docker_action(name)
                finally:
                    slow.stop()
                await self._read_state()
                self._note(result)
            except Exception as error:
                self._problem(error)
            finally:
                self._busy = False

        self.run_worker(act(), group="docker-action")

    def action_cancel(self) -> None:
        self._close()


#: How often the Dashboard page looks for a store update in progress.
_UPDATE_POLL_S = float(
    packaged_contract_value(
        "omnimarket.nodes.node_onex_setup_effect",
        "tui_bounds",
        "update_poll_seconds",
    )
)


#: From this width on, the running dashboard's address and the cloud one's stand side by
#: side, each on one line.
_BESIDE_WIDTH = 90


class DashboardScreen(_TabbedScreen[None]):
    """The local dashboard: its real state, and Start, Open and Stop (OMN-23413)."""

    TAB = "dashboard"

    def has_rows(self) -> bool:
        return False  # two panels, as tall as what they say

    def hint_key(self) -> str:
        running = self._dash_running
        if running is None:
            return "hint_dashboard_unknown"
        return "hint_dashboard_running" if running else "hint_dashboard_stopped"

    NOTE = "#bnote"
    PROBLEM = "problem_dashboard"

    CSS = """
    DashboardScreen.-shelled #board { padding: 1 0 1 1; scrollbar-size-vertical: 1; }
    /* The two panels end on the same row, whichever says more. */
    #dash-top { layout: grid; grid-size: 2; grid-columns: 1fr auto; grid-rows: auto; grid-gutter: 0 1; height: auto; }
    DashboardScreen Panel { height: 100%; padding: 1 2; }
    /* One above the other where the dashboard's address would not fit beside. */
    DashboardScreen.-stacked #dash-top { grid-size: 1; grid-columns: 1fr; grid-gutter: 0; }
    DashboardScreen.-stacked Panel { height: auto; }
    DashboardScreen.-stacked #cloud-panel { width: 100%; }
    DashboardScreen #local-panel { border: round $accent; border-title-color: $accent; border-title-style: bold; }
    #bstate, #bkeys, #bnote { height: auto; }
    #cloud-panel, #csoon { width: auto; }
    #csoon { height: auto; }
    """
    BINDINGS = [
        Binding("escape", "cancel", _say("button_cancel")),
        Binding("s", "start_or_stop", "Start or stop", show=False),
        Binding("enter", "open", _say("button_open"), show=False),
        Binding("c", "open_cloud", "Open the cloud dashboard", show=False),
        Binding("r", "refresh", "Refresh", show=False),
    ]

    def __init__(self, selection: ModelTuiSelection) -> None:
        super().__init__()
        self._selection = selection
        #: Whether the dashboard runs, once its state was read; ``None`` before.
        self._dash_running: bool | None = None
        self._state: Mapping[str, object] | None = None
        self._note_said = False

    def compose(self) -> ComposeResult:
        # Keep focus on the screen so an Esc followed immediately by a command
        # reaches the prompt.
        board = VerticalScroll(id="board")
        board.can_focus = False
        with board, Horizontal(id="dash-top"):
            with Panel(_say("dash_local"), id="local-panel"):
                yield Static(self._state_line(None), id="bstate")
                yield Static("", id="bkeys")
                yield Static("", id="bnote")
            with Panel(_say("dash_cloud"), id="cloud-panel"):
                yield Static(_cloud_panel(), id="csoon")

    def _put_note(self, widget: Static, line: Text | str) -> None:
        super()._put_note(widget, line)
        self._note_said = bool(str(line))
        self._fold_note()

    def _fold_note(self) -> None:
        """A note that says nothing takes no row."""
        for note in self.query("#bnote"):
            note.display = self._note_said

    def _stack(self) -> None:
        self.set_class(self.app.size.width < _BESIDE_WIDTH, "-stacked")

    def on_resize(self) -> None:
        super().on_resize()
        self._stack()

    def on_mount(self) -> None:
        self._stack()
        self._fold_note()
        self._read_state(cached=True)
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._redraw())
        # A start from here or from a terminal may be upgrading the store.
        self.set_interval(_UPDATE_POLL_S, self._watch_update)

    #: Whether the note line is the one saying the data is being updated.
    _saying_update = False

    def _note(self, text: Text | str, style: str = "muted") -> None:
        self._saying_update = False
        super()._note(text, style)

    def _watch_update(self) -> None:
        """Say the local data is being updated while it is (AC36)."""
        if not self.query("#bnote"):
            return
        if dashboard_updating(user_config_path().parent):
            if not self._saying_update:
                self._note(
                    Text(
                        UPDATING_LOCAL_DATA.removesuffix(tui_design().drawing.ellipsis),
                        style=_style("warning"),
                    )
                )
                self._saying_update = True
        elif self._saying_update:
            self._note("")

    def _redraw(self) -> None:
        self.usage_read()
        self.query_one("#csoon", Static).update(_cloud_panel())

    @_when_built
    def usage_read(self) -> None:
        if self._state is not None:  # since when it runs is read with the usage
            self._show_state(self._state)

    def action_refresh(self) -> None:
        self._note("")
        self._read_state()
        if isinstance(self.app, OnexApp):
            self.app.read_usage_again()

    def _state_line(self, state: Mapping[str, object] | None) -> Text:
        """The word beside the title: running with its pid, stopped, or not read."""
        words = tui_design().dashboard
        if state is None:
            return Text(
                words.state_reading.format(dot_reading=words.dot_reading),
                style=_style("muted", "bold"),
            )
        evidence = state.get("evidence")
        found = evidence if isinstance(evidence, Mapping) else {}
        if state.get("status") == "success" and found.get("url"):
            pid = found.get("pid")
            sentence = words.state_running if pid else words.state_running_nopid
            return Text(
                sentence.format(dot=words.dot_on, pid=pid),
                style=_style("success", "bold"),
            )
        return Text(
            words.state_stopped.format(dot_off=words.dot_off),
            style=_style("muted", "bold"),
        )

    def _read_state(self, *, cached: bool = False) -> None:
        app = self.app
        if not isinstance(app, OnexApp):
            return

        async def go() -> None:
            try:
                last = app.dashboard_last()
                if cached and last is not None:  # show the last state while opening
                    self._show_state(last)
                self._show_state(await app.dashboard_state())
            except NoMatches:  # the user left this tab while it was read
                return
            except Exception as error:
                self._read_failed(error)

        _: Worker[None] = self.run_worker(go, exclusive=True, group="dashboard-state")

    def _read_failed(self, error: BaseException) -> None:
        _LOG.warning("dashboard state could not be read: %r", error)
        words = tui_design().dashboard
        self._dash_running = None
        self._state = None
        self.show_hint()
        with contextlib.suppress(NoMatches):
            self.query_one("#bstate", Static).update(
                Text(
                    words.state_unread.format(dot_reading=words.dot_reading),
                    style=_style("warning", "bold"),
                )
            )
            self.query_one("#bkeys", Static).update("")
            self._note(Text(_say("dash_status_missing"), style=_style("warning")))

    def _show_state(self, state: Mapping[str, object]) -> None:
        if state.get("status") not in {"success", "unavailable", "action_required"}:
            self._read_failed(ValueError("dashboard status unavailable"))
            return
        evidence = state.get("evidence")
        found = evidence if isinstance(evidence, Mapping) else {}
        running = state.get("status") == "success" and bool(found.get("url"))
        self._dash_running = running
        self._state = state
        line = self._state_line(state)
        app = self.app
        since = app.usage.dashboard_since if isinstance(app, OnexApp) else None
        if running and since is not None:
            local = since.astimezone()
            said = (
                _say("dash_since_today", time=f"{local:%H:%M}")
                if local.date() == datetime.now().astimezone().date()
                else _say("dash_since", when=_when_words(local))
            )
            line.append(" " + said, f"not bold {_style('muted')}")
        if running:
            url = urlparse(str(found["url"]))
            address = f"{url.scheme}://{url.netloc.rsplit('@', 1)[-1]}"
            line.append(_say("hint_separator") + address, _style("foreground"))
        self.query_one("#bstate", Static).update(line)
        self.query_one("#bkeys", Static).update(
            keys_line(
                _say("dash_keys_running" if running else "dash_keys_stopped"),
                say=_say,
                style=_style,
            )
        )
        self.show_hint()

    def _show_selection(self) -> None:
        # No summary line here: the panels say it.
        self._read_state()

    async def _act(self, app: OnexApp, name: str) -> Text | str | None:
        """Run one dashboard command; a failure is one plain sentence, the raw
        cause goes to the log (OMN-26620 AC9)."""
        words = tui_design().dashboard
        argv = {
            "start": words.start,
            "open": words.open,
            "stop": words.stop,
        }[name]
        code, out, err = await app.capture_command(tuple(argv))
        document = _last_json_object(out) or {}
        opened = name == "open" and bool(document.get("opened"))
        if code or not (opened or document.get("status") == "success"):
            _LOG.warning(
                "dashboard %s failed: %s",
                name,
                document.get("fix") or _last_line(out, err),
            )
            said = _say("dash_retry", action=name)
            why = _last_line(out, err)
            reason = why.removeprefix("Error: ")
            # The lifecycle's own sentences say what a start tripped on (AC37);
            # open also names the address to open by hand, or the sign-in to do.
            if is_dashboard_sentence(reason):
                # Three lifecycle fixes include a terminal command. Keep the
                # reason and offer the corresponding action on this page.
                if "onex doctor" in reason:
                    said = _say("dash_reason_retry", reason=reason.partition(". ")[0])
                else:
                    said = reason
            elif name == "open" and reason.startswith(
                "No browser could be opened here."
            ):
                said = _say("dash_browser_closed")
                # Older CLIs return the browser address in this exact sentence.
                manual = re.fullmatch(
                    r"No browser could be opened here\. Open (https?://[\w.:-]+/?) yourself\.",
                    reason,
                )
                if manual:
                    said = reason
            line = Text(said, style=_style("warning"))
            self.app.notify(
                line.plain,
                title=_say("toast_failed"),
                severity="warning",
                timeout=tui_design().toast_seconds,
            )
            return line
        if name == "open":
            return Text(words.note_opened, style=_style("success"))
        if name == "stop":
            # A23 item 26 (AC138): read again; a stop that answered success while
            # the dashboard still runs is one amber line, not a tick.
            _, again_out, _ = await app.capture_command(tuple(words.status))
            again = _last_json_object(again_out) or {}
            evidence = again.get("evidence")
            if (
                again.get("status") == "success"
                and isinstance(evidence, Mapping)
                and evidence.get("url")
            ):
                app.remember_dashboard(again)
                with contextlib.suppress(NoMatches):
                    self._show_state(again)
                line = Text(
                    f"{tui_design().glyphs.warning} {_say('dash_not_stopped')}",
                    style=_style("warning"),
                )
                self.app.notify(
                    line.plain,
                    title=_say("toast_failed"),
                    severity="warning",
                    timeout=tui_design().toast_seconds,
                )
                return line
        # The reply says what is running now: show it at once, rather than
        # "Stopped" until the state is read again (end-to-end pass 2026-11-26).
        app.remember_dashboard(document)
        with contextlib.suppress(NoMatches):
            self._show_state(document)
        app.read_usage_again()
        done = words.note_started if name == "start" else words.note_stopped
        return Text(f"{tui_design().glyphs.done} {done}", style=_style("success"))

    def action_start_or_stop(self) -> None:
        if self._dash_running is None:
            return
        if self._dash_running:
            self.action_stop()
        else:
            self.action_start()

    def action_start(self) -> None:
        self._run(lambda app: self._act(app, "start"))

    def action_open(self) -> None:
        if self._dash_running:
            self._run(lambda app: self._act(app, "open"))

    def action_open_cloud(self) -> None:
        self._run(self._open_cloud)

    async def _open_cloud(self, _app: OnexApp) -> Text:
        """What a click on the cloud dashboard's address does."""
        words = tui_design().dashboard
        address = run_environment()[1]
        if address is None:  # the page shows none either
            return Text(words.could_not_read, style=_style("warning"))
        if await on_daemon_thread(partial(open_page, address)):
            return Text(words.note_opened, style=_style("success"))
        return Text(_say("page_not_opened", address=address), style=_style("warning"))

    def action_stop(self) -> None:
        self._run(lambda app: self._act(app, "stop"))

    def action_cancel(self) -> None:
        self._close()
