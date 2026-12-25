# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Docker and Dashboard pages of the onex TUI, and its small windows that ask a question."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast
from urllib.parse import urlparse

from omnibase_core.cli.cli_user_config import user_config_path
from rich.cells import cell_len
from rich.console import RenderableType
from rich.table import Table
from rich.text import Text
from textual import events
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
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import runs_today
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import (
    bar_chart,
    big_number,
    keys_line,
    unmeasured_words,
    week_figures,
    week_tiles,
)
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
from omnimarket.nodes.node_onex_setup_effect.metering_page import (
    MeteringSummary,
    parse_metering,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiModelUse,
)
from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _DOCKER_ACTIVE,
    _DOCKER_POLL_S,
    _LOG,
    _STACK_WIDTH,
    ModelTuiSelection,
    _hint_text,
    _last_json_object,
    _last_line,
    _say,
    _slow_job,
    _tab_hint,
    _when_words,
    metering_never_used,
)
from omnimarket.nodes.node_onex_setup_effect.tui_output import _cloud_panel
from omnimarket.nodes.node_onex_setup_effect.tui_tabs import (
    KeyScreen,
    KeysScreen,
    _HistoryWatch,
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


def update_bar_renderable(percent: int, width: int = 30) -> Text:
    """The installer's bar in the TUI's colours: done in primary, the rest muted."""
    cell = _say("update_bar_cell")
    filled = max(0, min(100, percent)) * width // 100
    bar = Text(cell * filled, style=_style("primary"))
    bar.append(cell * (width - filled), style=_style("muted"))
    bar.append(_say("update_bar_label", percent=percent), style=_style("primary"))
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


class _WeekChart(Static):
    """The Last 7 days chart. Its bars are drawn for its own width and height,
    so it is drawn again whenever they change: a chart drawn before the layout
    settled would stay too narrow, or be cut (integration I6, 2026-12-06)."""

    #: The content size the bars were last drawn for.
    drawn_for: tuple[int, int] | None = None

    def on_resize(self, _event: events.Resize) -> None:
        screen = self.screen
        if not isinstance(screen, DashboardScreen) or self.drawn_for is None:
            return
        if tuple(self.content_size) != self.drawn_for:
            screen.call_after_refresh(screen.draw_chart)


class DashboardScreen(_TabbedScreen[None]):
    """The local dashboard: its real state, and Start, Open and Stop (OMN-23413)."""

    TAB = "dashboard"

    def has_rows(self) -> bool:
        app = self.app
        return isinstance(app, OnexApp) and bool(app.usage.days)

    def hint_key(self) -> str:
        running = self._dash_running
        if running is None:
            return "hint_dashboard_unknown"
        return "hint_dashboard_running" if running else "hint_dashboard_stopped"

    NOTE = "#bnote"
    PROBLEM = "problem_dashboard"

    CSS = """
    DashboardScreen.-shelled #board { padding: 1 0 1 1; scrollbar-size-vertical: 1; }
    DashboardScreen Panel { height: auto; padding: 1 2; }
    #dash-top { height: auto; }
    DashboardScreen #local-panel { width: 3fr; border: round $accent; border-title-color: $accent; border-title-style: bold; }
    DashboardScreen #cloud-panel { width: 1fr; margin-left: 1; height: 6; }
    DashboardScreen #week-panel, DashboardScreen #by-model { margin-top: 1; }
    /* The legend's blank row above it comes from the one under it (R1-15). */
    DashboardScreen #week-panel { height: auto; min-height: 13; padding: 1 2 0 2; }
    DashboardScreen #week-panel.-unavailable { padding: 1 2; }
    #week-panel.-unavailable #week-explanation { margin-top: 0; }
    DashboardScreen #week-panel.-unavailable { height: 1fr; min-height: 7; }
    /* Nothing measured yet: the week fits its one centred line (R1-13). */
    DashboardScreen.-rowless #week-panel.-unavailable { height: auto; min-height: 0; }
    DashboardScreen.-rowless #week-panel.-unavailable #week-row, DashboardScreen.-rowless #week-panel.-unavailable #week-left, DashboardScreen.-rowless #week-panel.-unavailable #usage-problem { height: auto; }
    DashboardScreen.-rowless #usage-problem { text-align: center; }
    DashboardScreen #week-panel.-uncharted { height: auto; min-height: 0; }
    #week-panel.-uncharted #week-row { height: auto; }
    #week-panel.-uncharted #week-left { width: 1fr; }
    #week-panel.-unavailable #week-row, #week-panel.-unavailable #week-left { height: 1fr; }
    #week-panel.-unavailable #usage-problem { height: 1fr; }
    DashboardScreen #week-panel.-measured { min-height: 12; }
    #week-row { height: 7; }
    #week-panel.-measured #week-row { height: 7; }
    #week-left { width: 3fr; height: auto; }
    #week-figures { height: auto; }
    #week-chart { width: 2fr; height: 100%; }
    DashboardScreen.-stacked #week-left { width: 2fr; }
    DashboardScreen.-stacked #week-chart { width: 3fr; }
    #csoon { height: auto; color: $muted; }
    #usage-totals, #usage-models, #usage-note { height: auto; }
    #usage-problem { height: auto; color: $warning; }
    /* A blank row between the weekdays and the legend (R1-15). */
    #week-explanation { height: auto; color: $muted; margin-top: 1; }
    /* The tiles' blank row moved inside them, above the digits (R1-15). */
    #week-tiles { height: auto; margin-bottom: 0; }
    .dash-tile { width: 1fr; height: auto; border: round $border; border-title-color: $muted; border-subtitle-color: $muted; padding: 0 1; }
    #tile-tokens { margin: 0 1; }
    DashboardScreen.-tiles #week-row { layout: vertical; height: auto; }
    DashboardScreen.-tiles #week-left { width: 100%; height: auto; }
    DashboardScreen.-tiles #week-chart { width: 100%; height: 7; }
    /* Below 30 rows (Amendment 23, item 37): the local dashboard and Cloud are
       one line, the 7-day panel is framed whole, and the page has no
       scrollbar beside the frames; the key line says pgdn when more is below. */
    DashboardScreen.-short #local-panel { border: none; padding: 0; width: 1fr; }
    DashboardScreen.-short #cloud-panel, DashboardScreen.-short #bkeys { display: none; }
    DashboardScreen.-short.-shelled #board { scrollbar-size-vertical: 0; }
    """
    BINDINGS = [
        Binding("escape", "cancel", _say("button_cancel")),
        Binding("s", "start_or_stop", "Start or stop", show=False),
        Binding("enter", "open", _say("button_open"), show=False),
        Binding("r", "refresh", "Refresh", show=False),
        Binding("up", "scroll_body('scroll_up')", show=False),
        Binding("down", "scroll_body('scroll_down')", show=False),
        Binding("pageup", "scroll_body('page_up')", show=False),
        Binding("pagedown", "scroll_body('page_down')", show=False),
        Binding("home", "scroll_body('scroll_home')", show=False),
        Binding("end", "scroll_body('scroll_end')", show=False),
    ]

    def __init__(self, selection: ModelTuiSelection) -> None:
        super().__init__()
        self._selection = selection
        #: Whether the dashboard runs, once its state was read; ``None`` before.
        self._dash_running: bool | None = None
        self._state: Mapping[str, object] | None = None
        self._note_said = False
        #: Set by /metering: the Usage panel takes the keyboard (AC48).
        self.focus_usage = False
        #: What `onex metering` last answered: reading, empty, failed or figures.
        self._metering: Any = "reading"

    def compose(self) -> ComposeResult:
        # Keep focus on the screen so an Esc followed immediately by a command
        # reaches the prompt. The screen forwards scrolling keys to the body.
        board = VerticalScroll(id="board")
        board.can_focus = False
        with board:
            with Horizontal(id="dash-top"):
                with Panel(_say("dash_local"), id="local-panel"):
                    yield Static(self._state_line(None), id="bstate")
                    yield Static("", id="bkeys")
                    yield Static("", id="bnote")
                with Panel(_say("dash_cloud"), id="cloud-panel"):
                    # OMN-27629 C4: the cloud runs saved here, and the dashboard.
                    yield Static(_cloud_panel(), id="csoon")
            with Panel(_say("dash_week"), id="week-panel"):
                # Tiles above a chart as wide as the panel, when the window is
                # tall enough; else the figures as words beside it (2026-12-05).
                with Horizontal(id="week-tiles"):
                    for name in ("tasks", "tokens", "saved"):
                        yield Static("", id=f"tile-{name}", classes="dash-tile")
                with Horizontal(id="week-row"):
                    # Figures, then what is not measured, beside the chart: no
                    # gap under the figures as tall as the chart (2026-12-05).
                    with Vertical(id="week-left"):
                        yield Static("", id="week-figures")
                        yield Static("", id="usage-problem")
                    yield _WeekChart("", id="week-chart")
                yield Static(_say("dash_modelled"), id="week-explanation")
            with Panel(_say("dash_models"), id="by-model"):
                yield Static("", id="usage-totals")
                yield Static("", id="usage-models")
                yield Static("", id="usage-note")

    async def action_scroll_body(self, action: str) -> None:
        board = self.query_one("#board")
        if self.has_class("-short") and action in ("page_down", "page_up"):
            # Whole panels: By model's top, or the top (A23 f4, item 4).
            by_model = self.query_one("#by-model")
            panel_top = by_model.virtual_region.y - by_model.styles.margin.top
            if action == "page_down" and board.scroll_y < panel_top:
                board.scroll_to(y=min(panel_top, board.max_scroll_y), animate=False)
                self.call_after_refresh(self.show_hint)
                return
            if action == "page_up" and board.scroll_y <= panel_top:
                board.scroll_home(animate=False)
                self.call_after_refresh(self.show_hint)
                return
        await self.app.run_action(action, board)
        self.call_after_refresh(self.show_hint)

    def show_hint(self) -> None:
        """The key line; below 30 rows, with pgdn while more is below (item 37)."""
        sentence = _say(self.hint_key())
        boards = self.query("#board")
        if (
            self.has_class("-short")
            and boards
            and boards.first().scroll_y < boards.first().max_scroll_y
        ):
            separator = _say("hint_separator")
            parts = sentence.split(separator)
            parts.insert(-2, _say("hint_more"))
            sentence = separator.join(parts)
        elif self.has_class("-short") and boards and boards.first().scroll_y > 0:
            separator = _say("hint_separator")
            parts = sentence.split(separator)
            parts.insert(-2, _say("dash_back_up"))
            sentence = separator.join(parts)
        for line in self.query(HintLine):
            line.update(_hint_text(sentence))

    def _fit_week(self) -> None:
        """Below 30 rows the 7-day panel reaches the row above the key line, so
        no frame under it is cut; By model is a pgdn away (item 37)."""
        if not (
            self.query("#board")
            and self.query("#week-panel")
            and self.query("#by-model")
        ):
            return  # a layout pass can land before the last panel has mounted
        board, week = self.query_one("#board"), self.query_one("#week-panel")
        if not getattr(self, "_watching_board", False):
            self._watching_board = True  # pgdn more goes once the end shows
            self.watch(board, "scroll_y", lambda _y: self.show_hint(), init=False)
        if not self.has_class("-short") or self.focus_usage:
            # /metering opens on By model, whole: the panel above keeps its size.
            week.styles.min_height = None
            # A screen swapped out mid-mount may not hold the panel yet.
            for by_model in self.query("#by-model"):
                by_model.styles.min_height = None
            return
        top = week.region.y + round(board.scroll_y) - board.content_region.y
        room = board.content_region.height - top
        if room > 0:
            week.styles.min_height = room
            # By model fills the next window, so pgdn shows it whole.
            by_model = self.query_one("#by-model")
            by_model.styles.min_height = (
                board.content_region.height - by_model.styles.margin.top
            )
        self.call_after_refresh(self.show_hint)

    #: The unread state's line, kept so a resize shows it again (item 37).
    _unread_line: Text | None = None

    def _compact(self, line: Text) -> RenderableType:
        """Below 30 rows: "Local dashboard", its state, and Cloud, on one line."""
        if not self.has_class("-short"):
            return line
        left = Text(_say("dash_local") + "  ", _style("foreground", "bold"))
        left.append_text(line)
        count = runs_today()
        cloud = Text(
            _say("dash_cloud_line_runs", count=count)
            if count
            else _say("dash_cloud_line"),
            _style("muted"),
        )
        bstate = self.query("#bstate")
        width = (
            bstate.first().content_region.width if bstate else 0
        ) or self.app.size.width - 3
        if left.cell_len + 2 + cloud.cell_len > width:
            # The local state is never cut for Cloud's words: Cloud goes.
            return left
        row = Table.grid(expand=True, padding=(0, 2))
        row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        row.add_column(justify="right", no_wrap=True)
        row.add_row(left, cloud)
        return row

    def _put_note(self, widget: Static, line: Text | str) -> None:
        super()._put_note(widget, line)
        self._note_said = bool(str(line))
        self._fold_note()

    def _fold_note(self) -> None:
        """Give the chart the empty note's row, including at 80 columns."""
        for note in self.query("#bnote"):
            note.display = self._note_said

    def on_mount(self) -> None:
        self._stack()
        self._show_week()
        self._read_state(cached=True)
        # Focusable only for /metering: /dashboard opens with nothing focused.
        self.query_one("#by-model").can_focus = self.focus_usage
        self._show_metering()
        self._read_metering()
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._redraw())
        # A start from here or from a terminal may be upgrading the store.
        self.set_interval(_UPDATE_POLL_S, self._watch_update)
        _HistoryWatch(self, self._history_changed)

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

    def _stack(self) -> None:
        self.set_class(self.app.size.width < _STACK_WIDTH, "-stacked")
        self._fold_note()

    def on_resize(self) -> None:
        super().on_resize()
        self._stack()
        self.call_after_refresh(self._resized)

    @_when_built
    def _resized(self) -> None:
        if self._state is not None:
            self._show_state(self._state)  # one line or the panels (item 37)
        else:
            unread = getattr(self, "_unread_line", None)
            line = unread.copy() if unread is not None else self._state_line(None)
            self.query_one("#bstate", Static).update(self._compact(line))
        self._show_week()
        self.call_after_refresh(self._fit_week)

    def _redraw(self) -> None:
        self.usage_read()
        self._show_metering()

    def _history_changed(self) -> None:
        """A task landed: the week, and the by-model figures, are read again."""
        self._read_metering()
        if isinstance(self.app, OnexApp):
            self.app.read_usage_again()

    def _read_metering(self) -> None:
        """The figures of `onex metering --json`, so both views agree (AC48)."""
        app = self.app
        if not isinstance(app, OnexApp):
            return

        async def go() -> None:
            found: Any = "failed"
            try:
                code, out, err = await asyncio.wait_for(
                    app.capture_command(("metering", "--json")), 20
                )
                if code:
                    if metering_never_used(f"{out}\n{err}"):
                        found = "empty"
                else:
                    summary = parse_metering(out or err)
                    if summary is not None:
                        found = summary
                        if not summary.tasks and not summary.models:
                            found = "empty"
            except Exception as error:  # a read is a convenience; say it plainly
                _LOG.warning("the usage read failed: %r", error)
            self._metering = found
            with contextlib.suppress(NoMatches):
                self._show_metering()
                self.call_after_refresh(self._focus_usage)

        _: Worker[None] = self.run_worker(go, exclusive=True, group="usage-metering")

    def _focus_usage(self) -> None:
        if self.focus_usage:
            for panel in self.query("#by-model"):
                panel.focus(scroll_visible=False)
                panel.scroll_visible(animate=False, force=True)

    @_when_built
    def _show_metering(self) -> None:
        totals = self.query_one("#usage-totals", Static)
        models = self.query_one("#usage-models", Static)
        note = self.query_one("#usage-note", Static)
        found = self._metering
        # Only the all-time read failed: the week read the same store, so By
        # model shows the week's rows, not a failure (screen review R1-15).
        week = self._week_by_model() if found == "failed" else None
        found = week or found
        note.display = week is None
        self._show_by_model()
        totals.display = models.display = not isinstance(found, str)
        if isinstance(found, str):
            key, role = {
                "reading": ("metering_reading", "muted"),
                "empty": ("metering_empty", "muted"),
                "failed": ("problem_metering", "warning"),
            }[found]
            note.update(Text(_say(key), style=_style(role)))
            return
        totals.update(
            Text(
                _say(
                    "usage_totals",
                    tasks=f"{found.tasks:,}",
                    tokens=found.tokens,
                    cost=found.cost,
                    saved=found.saved,
                ),
                style=_style("foreground", "bold"),
            )
        )
        table = Table(
            box=None,
            expand=True,
            pad_edge=False,
            padding=(0, 1),
            header_style=_style("muted", "bold"),
        )
        # A long model name folds onto its own line; nothing is cut (AC79).
        table.add_column(_say("metering_col_model"), ratio=1, overflow="fold")
        for head in ("tasks", "tokens", "cost"):
            table.add_column(
                _say(f"metering_col_{head}"), justify="right", no_wrap=True
            )
        table.add_column(_say("metering_col_saved"), justify="right", no_wrap=True)
        for name, runs, tokens, cost, saved in found.models:
            table.add_row(
                Text(name, _style("foreground", "bold")),
                Text(f"{runs:,}", _style("foreground")),
                Text(tokens, _style("info")),
                Text(cost, _style("foreground" if cost[:1] == "$" else "muted")),
                Text(saved, _style("success" if saved[:1] == "$" else "muted")),
            )
        if week is not None:
            # Its totals are the tiles above and its legend says what Saved
            # is, so the week's rows stand alone (screen review R1-15).
            totals.display = False
            models.update(table)
            note.update("")
            return
        # All time is the table's last row, not a sentence above it (2026-12-05).
        table.add_row(
            Text(_say("usage_all_time"), _style("foreground", "bold")),
            Text(f"{found.tasks:,}", _style("foreground", "bold")),
            Text(found.tokens, _style("info")),
            Text(
                found.cost, _style("foreground" if found.cost[:1] == "$" else "muted")
            ),
            Text(found.saved, _style("success" if found.saved[:1] == "$" else "muted")),
        )
        totals.display = False
        models.update(table)
        said = _say("metering_note")
        if any("*" in cell for row in found.models for cell in row[3:]):
            said = f"{_say('metering_partial')}\n{said}"
        note.update(Text(said, style=_style("muted")))

    def _week_by_model(self) -> MeteringSummary | None:
        """By model from the week's own record, for when only the all-time
        `onex metering` read failed: the tiles above read that record, so
        the panel does not say the usage could not be read (screen review
        R1-15). None when the week has no per-model rows."""
        app = self.app
        if not isinstance(app, OnexApp) or app.usage.unreadable:
            return None
        unmeasured = _say("config_not_measured")
        per: dict[str, list[ModelTuiModelUse]] = {}
        for day in app.usage.days:
            for use in day.by_model:
                per.setdefault(use.model, []).append(use)
        if not per:
            return None

        def money(values: list[Any]) -> str:
            if not values or any(v is None for v in values):
                return unmeasured
            return f"${sum(v for v in values if v is not None):.2f}"

        def tokens(values: list[Any]) -> str:
            if not values or any(v is None for v in values):
                return unmeasured
            return f"{sum(v for v in values if v is not None):,}"

        rows = tuple(
            (
                name,
                sum(u.tasks for u in uses),
                tokens([u.tokens for u in uses]),
                money([u.spent_usd for u in uses]),
                money([u.saved_usd for u in uses]),
            )
            for name, uses in per.items()
        )
        every = [u for uses in per.values() for u in uses]
        return MeteringSummary(
            period=_say("dash_week"),
            tasks=sum(u.tasks for u in every),
            tokens=tokens([u.tokens for u in every]),
            cost=money([u.spent_usd for u in every]),
            saved=money([u.saved_usd for u in every]),
            models=rows,
        )

    def _show_by_model(self) -> None:
        """No empty panel beside an unreadable week, unless it has figures or
        /metering asked for it (AC77)."""
        app = self.app
        if isinstance(app, OnexApp):
            self.query_one("#by-model").display = (
                bool(app.usage.days)
                or self.focus_usage
                or not isinstance(self._metering, str)
            )

    @_when_built
    def usage_read(self) -> None:
        if self._state is not None:
            self._show_state(self._state)
        else:
            self._show_week()
        if self._metering == "failed":  # By model can show the week now (R1-15)
            self._show_metering()

    def _show_week(self) -> None:
        """The last 7 days as measured: figures at the left, a bar a day."""
        app = self.app
        if not isinstance(app, OnexApp) or not self.query("#week-chart"):
            return
        days = app.usage.days
        tiles = self.app.size.height >= tui_design().dashboard.tiles_min_height
        self.set_class(tiles, "-tiles")
        self.query_one("#week-tiles").display = tiles and bool(days)
        self.query_one("#week-figures").display = bool(days) and not tiles
        self._show_by_model()
        problem = self.query_one("#usage-problem", Static)
        missing = any(d.saved_usd is None or d.spent_usd is None for d in days)
        missing = missing or any(
            row.spent_usd is None or row.saved_usd is None or row.partially_measured
            for day in days
            for row in day.by_model
        )
        week = self.query_one("#week-panel")
        week.set_class(not days, "-unavailable")
        week.set_class(bool(days) and not missing, "-measured")
        # Unmeasured savings chart the tasks a day instead (operator 2026-12-05).
        week.set_class(False, "-uncharted")
        self.query_one("#week-chart").display = bool(days)
        problem.display = not days or missing
        if not days:
            if self._dash_running is False:
                problem.update(
                    Text(_say("dash_usage_stopped"), style=_style("warning"))
                )
            elif app.usage_was_read and not app.usage.unreadable:
                # A23 item 33: nothing recorded yet is not an error.
                problem.update(Text(_say("usage_no_tasks"), style=_style("muted")))
            else:
                problem.update(
                    Text(_say("dash_usage_missing"), style=_style("warning"))
                )
            return
        if missing:
            problem.update(
                Text(unmeasured_words(days, say=_say), style=_style("warning"))
            )
        self.query_one("#week-figures", Static).update(
            week_figures(
                days, say=_say, style=_style, compact=self.has_class("-stacked")
            )
        )
        self.call_after_refresh(self._draw_chart)

    def draw_chart(self) -> None:
        """The chart again, for its size now (I6)."""
        self._draw_chart()

    def _draw_chart(self) -> None:
        app = self.app
        if not isinstance(app, OnexApp):
            return
        chart = self.query_one("#week-chart", _WeekChart)
        width, height = chart.content_size
        days = app.usage.days
        if self.has_class("-tiles") and days:
            self._show_tiles()
        chart.update(
            bar_chart(
                days,
                say=_say,
                style=_style,
                width=width,
                height=height,
                tasks=any(day.saved_usd is None for day in days),
            )
        )
        chart.drawn_for = (width, height)

    def _show_tiles(self) -> None:
        """Each tile's figure: large when the tile has room, else in words."""
        app = self.app
        if not isinstance(app, OnexApp):
            return
        font = tui_design().dashboard.digits
        drawn: list[tuple[Static, list[str], str, str]] = []
        for name, title, figure, role, under in week_tiles(app.usage.days, say=_say):
            tile = self.query_one(f"#tile-{name}", Static)
            tile.border_title = title
            tile.border_subtitle = under
            rows = big_number(figure, font)
            room = tile.content_size.width
            fits = bool(rows) and room > 0 and cell_len(rows[0]) <= room
            drawn.append((tile, rows if fits else [], figure, role))
        # One height for all three, so the row of tiles ends on one line.
        # Large digits get a blank row above them: their last row is half
        # blocks, so the figure sits in the middle of its tile, not against
        # the title (screen review R1-15).
        big = max((len(rows) for _, rows, _, _ in drawn), default=0)
        tall = big + 1 if big else 1
        for tile, rows, figure, role in drawn:
            shown = rows or [figure]
            above = tall - len(shown) if rows else (tall - 1) // 2
            rows = [""] * above + shown + [""] * (tall - len(shown) - above)
            tile.styles.height = tall + 2
            tile.update(Text("\n".join(rows), style=_style(role, "bold")))

    def action_refresh(self) -> None:
        self._note("")
        self._read_state()
        self._read_metering()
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
        # Kept, so a resize (one line below 30 rows, item 37) shows it again.
        self._unread_line = Text(
            words.state_unread.format(dot_reading=words.dot_reading),
            style=_style("warning", "bold"),
        )
        with contextlib.suppress(NoMatches):
            self.query_one("#bstate", Static).update(
                self._compact(self._unread_line.copy())
            )
            self.query_one("#bkeys", Static).update("")
            self._note(Text(_say("dash_status_missing"), style=_style("warning")))
            self._show_week()

    def _show_state(self, state: Mapping[str, object]) -> None:
        if state.get("status") not in {"success", "unavailable", "action_required"}:
            self._read_failed(ValueError("dashboard status unavailable"))
            return
        evidence = state.get("evidence")
        found = evidence if isinstance(evidence, Mapping) else {}
        running = state.get("status") == "success" and bool(found.get("url"))
        self._dash_running = running
        self._state = state
        self._unread_line = None
        line = self._state_line(state)
        app = self.app
        since = app.usage.dashboard_since if isinstance(app, OnexApp) else None
        if running and since is not None and not self.has_class("-short"):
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
        self.query_one("#bstate", Static).update(self._compact(line))
        self.query_one("#bkeys", Static).update(
            keys_line(
                _say("dash_keys_running" if running else "dash_keys_stopped"),
                say=_say,
                style=_style,
            )
        )
        self.show_hint()
        self._show_week()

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

    def action_stop(self) -> None:
        self._run(lambda app: self._act(app, "stop"))

    def action_cancel(self) -> None:
        self._close()
