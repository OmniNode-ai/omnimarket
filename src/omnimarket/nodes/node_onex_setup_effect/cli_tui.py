# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex tui`: a full-screen front end over the onex CLI (OMN-23413).

Laid out like open-source coding-agent terminal UIs: an output pane, one input
line, a status bar. `/` opens a palette listing only the commands declared in
``tui_design.yaml``'s ``customer_commands``, not the full CLI tree. Text typed
without `/` is sent to `onex delegate`. Every action runs the same `onex`
command the CLI runs; nothing here re-implements setup, routing or settings.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shlex
import shutil
import signal
import sys
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote, urlencode

import click
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import SecretStr
from rich.cells import cell_len, set_cell_size
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult, SystemCommand
from textual.await_complete import AwaitComplete
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.theme import Theme
from textual.timer import Timer
from textual.widgets import Input, OptionList, Static
from textual.worker import Worker

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.handlers.shown_values import shown_money
from omnimarket.handlers.task_context import FEWER, LEFT_OUT, STAYS
from omnimarket.handlers.update_record import NEVER, Choice, chosen, keep, kept
from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.nodes.node_onex_setup_effect import cli_config_page
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    CLOUD_SIGN_IN_FIRST,
    cloud_blocker,
    cloud_failure_line,
    cloud_failure_turns_off,
    cloud_reason_turns_off,
    cloud_refusal_line,
    cloud_runs_dir,
    next_task_type,
    run_environment,
    save_cloud,
)
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard import onex_root
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import SlowJob
from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask
from omnimarket.nodes.node_onex_setup_effect.cli_model_page import why
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import (
    MODELS_FIRST,
    STATE_DONE,
    STATE_OFF,
    STATE_ON,
)
from omnimarket.nodes.node_onex_setup_effect.cli_task_failure import (
    no_model_set_up,
    task_failure,
    task_too_long,
)
from omnimarket.nodes.node_onex_setup_effect.cli_task_mark import marking_cause
from omnimarket.nodes.node_onex_setup_effect.cli_theme import colours_for, recolour
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.doctor_page import (
    DoctorPage,
    render_doctor_page,
)
from omnimarket.nodes.node_onex_setup_effect.handlers import system_programs
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    SEPARATE_RUNS,
    HandlerOnexCommand,
    on_daemon_thread,
    route_commands,
    stop_running,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_account_watch import (
    UNREADABLE,
    HandlerSetupAccountWatch,
    signs_here,
    who_and_how,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_add_models import (
    HandlerSetupAddModels,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_cloud_end import (
    HandlerSetupCloudEnd,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_cloud_key import (
    HandlerSetupCloudKey,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_computer_on_page import (
    HandlerSetupComputerOnPage,
    ProtocolFirstList,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_header_text import (
    HandlerSetupHeaderText,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_save_models import (
    HandlerSetupSaveModels,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_settings_page import (
    HandlerSetupSettingsPage,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_sign_command import (
    HandlerSetupSignCommand,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_undo_removal import (
    HandlerSetupUndoRemoval,
    with_cloud_lines,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.project_files import names_here
from omnimarket.nodes.node_onex_setup_effect.metering_page import (
    MeteringTable,
    parse_metering,
)
from omnimarket.nodes.node_onex_setup_effect.model_readiness import models_that_can_run
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_account_look import (
    ModelSetupAccountLook,
    ModelSetupAccountSeen,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_add_models import (
    ModelSetupAddModels,
    ModelSetupCloudKey,
    ModelSetupCloudKeys,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_sign_command import (
    ModelSetupSignCommand,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_status import (
    ModelTuiStatus,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import ModelTuiUsage
from omnimarket.nodes.node_onex_setup_effect.plain_messages import plain_message
from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp, ProtocolSignIn
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _CATALOG,
    _CLOUD_SYNC,
    _GATE_SECONDS,
    _LAST_REFUSAL,
    _LOG,
    _ROWS,
    _SETTINGS_FILE,
    _SETUP_HANDLER,
    _STATE_GROUPS,
    _SWITCH_GROUPS,
    AgentStore,
    LaunchStore,
    ListModels,
    LoadIndex,
    ModelTuiCommand,
    ModelTuiDelegationChoice,
    ModelTuiSelection,
    ModelTuiSetupChoice,
    ProtocolTuiRunner,
    ReadServer,
    StatusStore,
    StoredKey,
    TestedCatalog,
    ThemeStore,
    _count,
    _default_index,
    _default_read_server,
    _delegation_fix,
    _delegation_read,
    _delegation_state,
    _failed_cost,
    _failure_reason,
    _finite,
    _hint,
    _hook_presence,
    _hosted,
    _is_customer_command,
    _json_rows,
    _key_host,
    _label,
    _last_json_object,
    _last_line,
    _lazy,
    _listed_entry,
    _load_usage,
    _log_failed_command,
    _measured_cost,
    _model_asked,
    _not_saved,
    _offered,
    _on_server,
    _onex_message,
    _picker,
    _preload,
    _printable,
    _quits,
    _safe_index,
    _say,
    _shows_as_lines,
    _sign_in_cause,
    _sign_in_says,
    _slow_job,
    _status_timeout,
    _stopped_by,
    _summary_text,
    _tested_line,
    _tests_stamp,
    _too_long,
    _version,
    _where_it_went,
    _whole,
    apply_theme,
    claude_code_state,
    command_tree,
    help_renderable,
    icon,
    literal_scan,
    metering_never_used,
    plain_reason,
    selected_models,
    server_models,
    sign_in_required,
    signed_in_account,
    stay_signed_in_offered,
    tips_visible,
    warning_text,
)
from omnimarket.nodes.node_onex_setup_effect.tui_dashboard import (
    DashboardScreen,
    DockerLogScreen,
    DockerScreen,
    QuitWhileBusyScreen,
    ResetStackScreen,
    StopStackScreen,
)
from omnimarket.nodes.node_onex_setup_effect.tui_delegation import (
    DelegationScreen,
    _BoxSwitch,
)
from omnimarket.nodes.node_onex_setup_effect.tui_follow_up import Talk
from omnimarket.nodes.node_onex_setup_effect.tui_models import (
    ModelPickScreen,
    ProviderModelsScreen,
    RemoveModelScreen,
    RemoveProviderScreen,
    SetupScreen,
)
from omnimarket.nodes.node_onex_setup_effect.tui_output import (
    AnswerMarkdown,
    DoneTask,
    KeyFooter,
    OutputBlock,
    OutputPane,
    RunCard,
    TaskCard,
    _claude_missing,
    _CommandMenu,
    _draw_diagram,
    activity_renderable,
    answer_renderable,
    facts_renderable,
    flow_renderable,
    goodbye,
    summary_renderable,
    task_echo_renderable,
    welcome_renderable,
)
from omnimarket.nodes.node_onex_setup_effect.tui_privacy import PrivacyScreen
from omnimarket.nodes.node_onex_setup_effect.tui_providers import ProvidersScreen
from omnimarket.nodes.node_onex_setup_effect.tui_restart import (
    ModelKeptSession,
    add_note,
    bring_back,
    remember,
    remembered,
)
from omnimarket.nodes.node_onex_setup_effect.tui_settings import (
    CloudSetupScreen,
    ResumeScreen,
    SettingsScreen,
    ThemePickScreen,
    ThemeScreen,
)
from omnimarket.nodes.node_onex_setup_effect.tui_tabs import (
    ComputerOnPageScreen,
    KeyInCloudScreen,
    KeyScreen,
    KeysScreen,
    PromptInput,
    SignedInScreen,
    SignInScreen,
    StaySignedInScreen,
    _page_title,
    _TabbedScreen,
)
from omnimarket.nodes.node_onex_setup_effect.tui_update import (
    QuietLoad,
    UpdateJob,
    UpdateWindow,
    line_of,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    badge_for,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
        HandlerOnexUpdate,
    )


#: What moved to the other files of the onex TUI, ``tui_*.py``, and is still taken from here.
__all__ = [
    "_CATALOG",
    "_STATE_GROUPS",
    "AgentStore",
    "AnswerMarkdown",
    "CloudSetupScreen",
    "DashboardScreen",
    "DelegationScreen",
    "DockerLogScreen",
    "DockerScreen",
    "KeyFooter",
    "KeyScreen",
    "KeysScreen",
    "LaunchStore",
    "ModelPickScreen",
    "ModelTuiDelegationChoice",
    "ModelTuiSelection",
    "ModelTuiSetupChoice",
    "ModelTuiStatus",
    "OutputBlock",
    "OutputPane",
    "PastTask",
    "PrivacyScreen",
    "PromptInput",
    "ProviderModelsScreen",
    "ProvidersScreen",
    "QuitWhileBusyScreen",
    "RemoveModelScreen",
    "RemoveProviderScreen",
    "ResetStackScreen",
    "ResumeScreen",
    "RunCard",
    "SettingsScreen",
    "SetupScreen",
    "SignInScreen",
    "SignedInScreen",
    "StatusStore",
    "StaySignedInScreen",
    "StopStackScreen",
    "TaskCard",
    "ThemePickScreen",
    "ThemeScreen",
    "ThemeStore",
    "UpdateWindow",
    "_BoxSwitch",
    "_TabbedScreen",
    "_default_index",
    "_default_read_server",
    "_delegation_read",
    "_delegation_state",
    "_draw_diagram",
    "_hint",
    "_hook_presence",
    "_hosted",
    "_is_customer_command",
    "_key_host",
    "_label",
    "_lazy",
    "_listed_entry",
    "_not_saved",
    "_offered",
    "_page_title",
    "_picker",
    "_printable",
    "_say",
    "_sign_in_cause",
    "_slow_job",
    "_stopped_by",
    "_style",
    "_summary_text",
    "_tested_line",
    "activity_renderable",
    "answer_renderable",
    "apply_theme",
    "claude_code_state",
    "command_tree",
    "datetime",
    "facts_renderable",
    "flow_renderable",
    "help_renderable",
    "icon",
    "literal_scan",
    "metering_never_used",
    "names_here",
    "parse_metering",
    "plain_reason",
    "selected_models",
    "server_models",
    "setup_provider_traits",
    "sign_in_required",
    "signed_in_account",
    "summary_renderable",
    "task_echo_renderable",
    "tips_visible",
    "tui_design",
    "welcome_renderable",
]


#: What OnexTui.run returns when the person chose Restart now after /update;
#: tui_command then starts the updated onex in its place (OMN-25070 AC33).
#: An int, as the app's other exit value (0) is; no other exit uses it.
RESTART = 75
#: How often an update that is open looks whether a task runs.
_UPDATE_LOOK_S = float(
    packaged_contract_value(
        "omnimarket.nodes.node_onex_setup_effect", "tui_bounds", "update_look_seconds"
    )
)
#: How long a task that began in another window is waited for, once the TUI has closed.
UPDATE_WAITS_FOR_A_TASK = float(
    packaged_contract_value(
        "omnimarket.nodes.node_onex_setup_effect",
        "tui_bounds",
        "update_waits_for_a_task_seconds",
    )
)
#: The daily update check reads the package index at most this often.
_UPDATE_CHECK_SECONDS = 24 * 3600
#: How long the daily check may wait for the index before it gives up quietly.
_UPDATE_CHECK_TIMEOUT = 10.0


def _updater() -> HandlerOnexUpdate:
    """The handler /update runs: onex update's own (OMN-25070 AC33)."""
    from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
        HandlerOnexUpdate,
    )

    return HandlerOnexUpdate()


def _update_checked_today() -> bool:
    """Whether the index was read for an update in the last day."""
    checked = kept(onex_root()).get("checked_at")
    if not isinstance(checked, int | float):
        return False
    return time.time() - checked < _UPDATE_CHECK_SECONDS


async def load_status() -> ModelTuiStatus:
    """Default model and delegation state, read through the CLI's own JSON output."""
    runner = HandlerOnexCommand()
    lines: list[str] = []
    connected: list[str] = []
    listed_code, connected_code = await asyncio.gather(
        runner.stream(("models", "list", "--json"), lines.append),
        runner.stream(("models", "connections", "--json"), connected.append),
    )
    if listed_code != 0:
        raise RuntimeError("models list could not be read")
    if connected_code != 0:
        raise RuntimeError("models connections could not be read")
    try:
        rows = _lazy(_ROWS).model_status_rows(lines)
    except ValueError as error:
        raise RuntimeError("models list returned invalid model status") from error
    try:
        connections = _lazy(_ROWS).connection_result("\n".join(connected))
    except ValueError as error:
        raise RuntimeError(
            "models connections returned invalid configuration"
        ) from error
    if connections.status != "ready":
        raise RuntimeError("models connections could not be read")
    # The footer counts the same selection as the tables. Supplemental model
    # metadata is unnecessary for this count and must not trigger a network read.
    selection = selected_models(
        rows,
        [row.model_dump(mode="json") for row in connections.connections],
        _lazy(_CATALOG).EMPTY_INDEX,
        tests=[test.model_dump(mode="json") for test in connections.tests],
    )
    runnable = models_that_can_run(selection.entries)
    pick = selection.first_entry
    if pick not in runnable:
        pick = None
    hook: list[str] = []
    # The hook read asks Claude Code (about 3 s, 7 s measured 2026-11-15).
    code = await runner.stream(tui_design().delegation.claude_check, hook.append)
    delegation, hooks, problem = _delegation_read(code, "\n".join(hook))
    account = signed_in_account()
    return ModelTuiStatus(
        model=pick.model_id if pick is not None else None,
        first_url=pick.server_url if pick is not None else None,
        runnable_models=len(runnable),
        ready_models=sum(entry.status == "ready" for entry in runnable),
        models=len(selection.entries),
        providers=len(connections.connections),
        delegation=delegation,
        hooks=hooks,
        problem=problem,
        signed_in=account is not None,
        account=account,
    )


def _folder(room: int) -> str:
    """The working folder's own name, ``~`` for home; never a path. A name that
    does not fit ``room`` is cut and ends in the ellipsis (screen review R1-02)."""
    header = tui_design().header
    here = Path.cwd()
    if here == Path.home():
        return header.home
    shown = here.name or str(here)
    if len(shown) > room > len(header.ellipsis):
        shown = shown[: room - len(header.ellipsis)] + header.ellipsis
    return shown


def header_renderable(model: str | None, width: int) -> Text:
    """The two header rows: wordmark with the version, then model and folder."""
    return _header_text.handle(tui_design(), model, width, _version(), _folder)


_header_text = HandlerSetupHeaderText()


#: How long onex may take to end by itself once its window has closed (AC186).
_HUNG_UP_SECONDS = 5


class _Conversation(Vertical):
    """The output with the live line under it. The room for both changes with the window,
    with the command menu and when the first task takes the welcome's place."""

    def on_resize(self) -> None:
        cast(OnexTui, self.app).fit_log()


class OnexTui(OnexApp):
    """The onex terminal UI."""

    SCREENS = {"picker_keys": lambda: KeysScreen(picker=True)}
    #: The handlers behind the pages, built here where the TUI starts (OMN-27629).
    account_watch = HandlerSetupAccountWatch()
    settings_page = HandlerSetupSettingsPage()
    sign_command = HandlerSetupSignCommand()
    add_models = HandlerSetupAddModels()
    save_models = HandlerSetupSaveModels()
    cloud_end = HandlerSetupCloudEnd()
    cloud_key = HandlerSetupCloudKey()
    #: Sends the first list for "On your computer"; None while this onex has none (AC10).
    first_list: ProtocolFirstList | None = None

    def __init__(
        self,
        *,
        root: click.Group | None = None,
        runner: ProtocolTuiRunner | None = None,
        load_status: Callable[[], Awaitable[ModelTuiStatus]] | None = None,
        list_models: ListModels | None = None,
        load_index: LoadIndex | None = None,
        read_server: ReadServer | None = None,
        stored_key: StoredKey | None = None,
        load_usage: Callable[[], Awaitable[ModelTuiUsage]] | None = None,
        check_updates: bool = False,
    ) -> None:
        if root is None:
            from omnibase_core.cli.cli_commands import cli

            root = cli
        super().__init__(
            root=root,
            runner=runner or HandlerOnexCommand(),
            own_runner=runner is None,
            load_status=load_status or globals()["load_status"],
            list_models=list_models,
            load_index=load_index or _default_index,
            read_server=read_server or _default_read_server,
            stored_key=stored_key,
            load_usage=load_usage or _load_usage,
            check_updates=check_updates,
        )
        self.on_page = HandlerSetupComputerOnPage()
        #: The update that /update began. It goes on while its window is closed.
        self._update: UpdateJob | None = None
        self._update_ticker: Timer | None = None
        #: A new version that is loaded while the person works.
        self._ahead: QuietLoad | None = None
        #: The page from which ctrl+p chose the command that runs.
        self._came_from = ""
        #: What the onex before a restart kept, until it is shown (AC233).
        self.kept: ModelKeptSession | None = None

    def compose(self) -> ComposeResult:
        # OMN-23413: the log grows with what it holds and the live line sits
        # right under its last line, as in a coding agent's CLI, not at the
        # bottom of the window (operator 2026-11-13: "why too much gap").
        with Vertical(id="welcome"):
            yield Static(id="bigmark")
            with Vertical(id="guide-wrap"):
                yield Static(tui_design().welcome.guide.title, id="guide-title")
                yield Static(id="guide")
            yield Static(tui_design().welcome.diagram.heading, id="diagram-title")
            yield Static(id="diagram")
        yield Static(id="who")
        yield Static(id="header")
        yield Static(id="summary")
        yield Static(id="guide-compact")
        with _Conversation(id="conversation"):
            yield Static(id="next-step")
            yield OutputPane(id="output")
            yield Static(id="activity")
        yield Static(id="drawer")
        yield Static(id="updating")
        with Horizontal(id="promptrow"):
            yield Static(tui_design().glyphs.prompt, id="promptmark")
            yield PromptInput(
                id="prompt",
                placeholder=tui_design().prompt_placeholder,
            )
        menu = _CommandMenu()
        yield menu
        yield menu.more
        yield Static(id="status")

    def _watch_hangup(self) -> None:
        """Closing the terminal (SIGHUP) or ending the process (SIGTERM) stops the
        running task, as Esc does, and then the TUI exits (OMN-26620 AC121). The
        window is watched as well: no signal may come, or the loop be busy (AC186)."""
        loop = asyncio.get_running_loop()
        for caught in (signal.SIGHUP, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.add_signal_handler(caught, self._hung_up)

        def closed() -> None:
            self._end_soon()
            with contextlib.suppress(RuntimeError):  # the loop has ended already
                loop.call_soon_threadsafe(self._hung_up)

        watch = getattr(self._driver, "watch_window", None)
        if watch is not None:  # there is none on Windows, or without a terminal
            watch(closed)

    @staticmethod
    def _end_soon() -> None:
        from omnimarket.nodes.node_onex_setup_effect.tui_terminal import end_after

        end_after(_HUNG_UP_SECONDS)
        stop_running()

    def _hung_up(self) -> None:
        self._end_soon()
        if self._update is not None:
            self._update.halt()
        self.cancel_task()
        self.exit(0)

    async def on_mount(self) -> None:
        self._watch_hangup()
        # Screen review R1-10: the next step follows the setup state on every
        # launch, drawn when the setup read lands (_render_next_step).
        LaunchStore.bump()
        self.query_one("#bigmark", Static).update(self._bigmark())
        self._layout()  # starts the welcome's motion (E5)
        self._render_status()
        self._drawn_colours = colours_for(self)
        self.theme_changed_signal.subscribe(self, self._restyle)
        self.query_one("#prompt", Input).focus()
        self.watch(
            self.query_one("#prompt"), "selection", self.cursor_moved, init=False
        )
        self.sync_gate()
        # A sign-out in another window, or a deleted sign-in, is noticed here too.
        self.set_interval(_GATE_SECONDS, self._watch_gate)
        # The start-up reads are separate onex runs (SEPARATE_RUNS, OMN-26611): each
        # task copies this context when it is created, so only these reads, and
        # whatever they start, stay out of the TUI; a quit can end every one.
        separate = SEPARATE_RUNS.set(True)
        try:
            self.run_worker(self._refresh_status(), exclusive=True, group="status")
            # The model catalogue loads in a thread now the screen is up (see _lazy).
            self.run_worker(_preload, thread=True, group="preload")
            self._warming = asyncio.create_task(self.load_selection())
            # A failed start-up read is read again by the first tab; never unretrieved.
            self._warming.add_done_callback(lambda t: t.cancelled() or t.exception())
            if self._own_runner:
                # Only the real CLI is slow to start; a given runner is read on demand.
                self._dashboard_warm = asyncio.create_task(self._read_dashboard())
                self._dashboard_warm.add_done_callback(
                    lambda t: t.cancelled() or t.exception()
                )
        finally:
            SEPARATE_RUNS.reset(separate)
        self.run_worker(self._find_example(), group="example")
        if self._check_updates:
            self.run_worker(self._daily_update_check(), group="update-check")

    async def _daily_update_check(self) -> None:
        """At most once a day, in the background: name a newer onex in one line, for those
        who allowed it after it is loaded (OMN-26620 AC234). Nobody who turned this off is
        looked up for.

        Offline, slow or failing, it says nothing and never holds up the start
        (OMN-25070 AC33, failure mode 7).
        """
        from omnimarket.models.onex_update import ModelOnexUpdateRequest

        choice = chosen(onex_root())
        if choice == NEVER or _update_checked_today():
            return
        if choice == "load":
            self._load_ahead()
            return
        keep(onex_root(), checked_at=time.time())
        try:
            newer = await asyncio.wait_for(
                on_daemon_thread(partial(_updater().newer, ModelOnexUpdateRequest())),
                timeout=_UPDATE_CHECK_TIMEOUT,
            )
        except (ModelOnexError, OSError, TimeoutError, ValueError):
            return
        if newer:
            self._say_newer(newer, False)

    def _say_newer(self, version: str, loaded: bool) -> None:
        name = "update_loaded_ahead" if loaded else "update_available"
        said = Text(_say(name, version=version), style=_style("info"))
        self._write(said, kind="newer")

    def _load_ahead(self) -> None:
        """Load a newer onex while the person works. /update loads it itself."""
        self._end_load_ahead()
        if self._update is None:
            tell = partial(self.call_later, self._say_newer)
            self._ahead = QuietLoad(_updater, tell)

    def _end_load_ahead(self) -> None:
        if self._ahead is not None:
            self._ahead.halt()
            self._ahead = None

    def updates_chosen(self, choice: Choice) -> None:
        if choice == "load":
            self._load_ahead()
        else:
            self._end_load_ahead()

    def _esc_cancels(self) -> bool:
        """Esc in the window /update is for the load that runs there (AC210, AC232)."""
        job = self._update
        loads = job is not None and job.runs
        return super()._esc_cancels() or (
            loads and isinstance(self.screen, UpdateWindow)
        )

    def _open_update(self) -> None:
        """/update: one window does all of it, also for an update that goes on (AC232)."""
        page, self._came_from = self._came_from, ""
        self._end_load_ahead()
        if self._update is None:
            tell = partial(self.call_later, self._draw_update)
            self._update = UpdateJob(_updater, _version(), tell)
            self._update.look()
            self._update_ticker = self.set_interval(_UPDATE_LOOK_S, self._watch_update)
        self.push_screen(UpdateWindow(self._update), partial(self._update_closed, page))
        self._draw_update()

    def _draw_update(self) -> None:
        """The update said something new: the window shows it, or the one line that stands
        for the window while it is closed."""
        job = self._update
        if job is None or not self.screen_stack:
            return
        job.drawn()
        windows = [s for s in self._screen_stack if isinstance(s, UpdateWindow)]
        ready = job.state == "ready"
        if ready and job.at_once and windows:
            job.at_once = False
            windows[0].dismiss("restart")
            return
        for window in windows:
            window.draw()
        if ready and not windows and not self._update_told:
            self.toast(_say("update_ready", version=job.target), "success")
        self._update_told = ready
        self._show_update_line(None if windows else job)

    #: Whether it was said that the update is ready.
    _update_told = False

    def _show_update_line(self, job: UpdateJob | None) -> None:
        said = line_of(job, self.size.width - 2) if job else None
        main = self._main()
        main.set_class(said is not None, "-updating")
        for line in main.query("#updating").results(Static):
            line.update(said or "")
        gate = self._gate()
        if gate:
            gate.update_says(said)

    def _watch_update(self) -> None:
        """A task may have begun or ended, in this window or in another one."""
        job = self._update
        if job is None or not self.screen_stack:
            return
        job.look_for_tasks(here=self.busy())
        waited = job.after_task and not job.task and self._at_rest()
        if not (waited and self._restart_updated()):
            self._draw_update()

    def _at_rest(self) -> bool:
        """Whether no page or question is open that a restart would close."""
        gate = self._gate()
        return self.screen is self._main() or (
            self.screen is gate and gate is not None and not gate.waits
        )

    def _update_closed(self, page: str, wanted: str | None) -> None:
        job = self._update
        if job is None or (wanted == "restart" and self._restart_updated(page)):
            return
        if not job.runs and job.state != "ready":  # it was read, whatever it said
            self._update = None
            if self._update_ticker is not None:
                self._update_ticker.stop()
            if job.leaves_a_load:
                self._load_ahead()
        self._show_update_line(self._update)
        if page:  # /update was chosen with ctrl+p on this page
            self.change_page(partial(self._shortcut, page))

    def _restart_updated(self, page: str = "") -> bool:
        """Close onex for the new one, which opens on ``page`` again. Not when a task began
        at the last moment: then the restart waits for it."""
        job = self._update
        if job is None or job.state != "ready":
            return False
        job.look_for_tasks(here=self.busy())
        if job.task:
            job.after_task = True
            return False
        remember(self, page, _version())
        self.exit(RESTART)
        return True

    @property
    def switches_to(self) -> str:
        """The version that takes the place of this one after a restart."""
        return self._update.target if self._update else ""

    def end_update(self) -> str:
        """The TUI has closed: a new onex that is ready takes its place, and a load ends.
        What came of it, for the terminal; nothing when onex restarts as the new one, which
        says so itself."""
        self._end_load_ahead()
        if self._update is None:
            return ""
        if self.return_code:  # onex broke down: nothing is changed after that
            self._update.halt()
        said = self._update.finish(UPDATE_WAITS_FOR_A_TASK)
        new = self._update.state == "installed"
        return "" if new and self.return_value == RESTART else said

    def _restyle(self, _theme: Theme) -> None:
        """The theme changed: the text on screen is drawn again in its colours (AC5)."""
        if not self.screen_stack:
            return  # the app is closing
        main = self._main()
        main.query_one("#who", Static).update(self._who())
        main.query_one("#bigmark", Static).update(self._bigmark())
        self._render_status()
        self._render_guide()
        main.query_one("#output", OutputPane).restyle()
        # Lines drawn before the change, the key line of an open window
        # among them, in the new theme's colours (Amendment 23, AC155).
        before = getattr(self, "_drawn_colours", None)
        after = colours_for(self)
        self._drawn_colours = after
        if before is not None and before != after:
            for screen in self.screen_stack:
                for drawn in screen.query(Static):
                    content = drawn.content
                    if isinstance(content, Text):
                        drawn.update(recolour(content, before, after))
        for screen in self.screen_stack:
            if isinstance(screen, ThemeScreen):
                screen.restyle()

    async def _refresh_status(self) -> None:
        # Only the newest read is shown: a slow start-up read that lands after
        # the read an action started never puts the older state back (AC7).
        self._status_reads += 1
        read = self._status_reads
        try:
            status = await asyncio.wait_for(self._load_status(), _status_timeout())
        except Exception as error:  # status is a convenience; never crash on it
            _LOG.warning("the delegation status read failed: %s", error, exc_info=True)
            # The status block and the footer say it; the raw error stays in the log.
            plain_message(
                error, what="read the delegation status", next_step="Run /doctor."
            )
            status = self._status.model_copy(
                update={
                    "delegation": "unknown",
                    "hooks": {},
                    # OMN-26620 AC115: a setup that cannot be read shows no count
                    # and no model from the last good read. A read that only took
                    # too long says nothing of the setup: the saved one stays.
                    **(
                        {}
                        if isinstance(error, TimeoutError)
                        else {
                            "model": None,
                            "first_url": None,
                            "models": None,
                            "runnable_models": None,
                            "ready_models": None,
                        }
                    ),
                    "problem": str(error) or type(error).__name__,
                    # Read from disk by itself: the failed read says nothing of
                    # it, and a sign-out just before must show.
                    "account": (account := signed_in_account()),
                    "signed_in": account is not None,
                }
            )
        else:
            if status.problem:  # a failed read is said plainly, its cause logged
                _LOG.warning("the delegation status was unreadable: %s", status.problem)
            elif read == self._status_reads:
                StatusStore.save(status)
        if read != self._status_reads:
            _LOG.info("an older status read landed after a newer one; dropped")
            return
        self._show_status(status)
        self._repair_old_delegation(status.hooks.get("repair"))

    async def _keep_task(self, task: str) -> None:
        """Keep ``task`` until a model is set up, say so, and go where one is added."""
        said = "task_no_model" if self.kept_task is None else "task_kept_new"
        self._write(warning_text(_say(said)))
        self.kept_task = task
        if len(self.screen_stack) == 1:
            await self._shortcut("config")

    def _run_kept_task(self) -> None:
        """Send the kept task, once, as soon as a model can run it: the page the
        model was added on closes, so the answer comes in sight. An open window, a
        page at work and a running command are waited for; each tries again as it ends."""
        task, status, screen = self.kept_task, self._status, self.screen
        if task is None or not status.models or status.runnable_models == 0:
            return
        page = screen if isinstance(screen, _TabbedScreen) else None
        if (
            self._active_task is not None
            or len(self.screen_stack) > (1 if page is None else 2)
            or (page is not None and page.at_work())
        ):
            return
        self.kept_task = None
        if page is not None:
            page.close_page()
        self._start_task(partial(self._delegate, task))

    def pop_screen(self) -> AwaitComplete:
        """Every page and window closes through here; the kept task may wait for it."""
        closing = super().pop_screen()
        if self.kept is not None:  # the sign-in screen may be gone now
            self.call_after_refresh(self._bring_back)
        if self.kept_task is not None:
            self.call_after_refresh(self._run_kept_task)
        return closing

    def _show_status(self, status: ModelTuiStatus) -> None:
        """The status bar and any open /delegation tab show ``status``: a tab
        opened before a read landed is redrawn when it lands (review 2026-11-15)."""
        self._status = status
        self._status_read = True
        self._setup_seen.set()
        self._recheck_cloud()
        self._render_status()
        self._render_guide()
        self._render_next_step()
        self.sync_gate(glance=True)
        for screen in self.screen_stack:
            if isinstance(screen, DelegationScreen):
                screen.show_state(status.delegation, status.hooks)
        self._run_kept_task()

    def _forget_delegation(self) -> None:
        """Delegation may have changed: unread until the next read lands."""
        self._show_status(
            self._status.model_copy(
                update={"delegation": None, "hooks": {}, "problem": None}
            )
        )

    def open_section(self, name: str) -> None:
        """A section clicked in the sidebar: that page takes this one's place."""
        screen = self.screen
        if name == "settings":
            if isinstance(screen, SettingsScreen):
                return
            if isinstance(screen, _TabbedScreen):
                screen.close_page()
            self.push_screen(SettingsScreen())
        elif isinstance(screen, _TabbedScreen):
            if name != screen.TAB:
                screen.leave_for(name)
        else:
            if isinstance(screen, SettingsScreen):
                screen.dismiss(None)
            self.change_page(partial(self.switch_tab, name))

    def _render_status(self, terminal_width: int | None = None) -> None:
        if not self.is_running:  # leaving: the screens close before the clocks stop
            return
        width = (self.size.width if terminal_width is None else terminal_width) - 2
        self.refresh_shell()
        sep = (tui_design().drawing.wide_separator, _style("muted"))
        status = self._status
        main = self._main()
        self._draw_who()
        main.query_one("#header", Static).update(
            header_renderable(
                _on_server(status.model, status.first_url)
                if status.model
                else (
                    _say("header_auto")
                    if status.models and status.runnable_models != 0
                    else None
                ),
                max(width, 0),
            )
        )
        main.query_one("#bigmark", Static).update(self._bigmark())
        main.query_one("#summary", Static).update(
            summary_renderable(status)  # the saved setup until the read lands
        )
        # Local or Cloud is drawn first, so its words take their room first.
        mode = self._mode_segment()
        mode_cells = cell_len(mode[0]) if mode else 0
        pill = tui_design().model_table.status_pill
        on = status.delegation == "hook"
        paused = {key for key, state in status.hooks.items() if state == "paused"}
        delegating = (
            "delegation_hook_paused" if "prompt_hook" in paused else "delegation_hook"
        )
        delegation = {
            "hook": (_say(delegating), _style("success", "bold")),
            STATE_OFF: (_say("delegation_off"), _style("muted")),
            "unknown": (_say("delegation_unknown"), _style("warning")),
        }.get(
            status.delegation or "",
            (_say("delegation_reading"), _style("muted", "italic")),
        )
        if _claude_missing(status):
            delegation = (_say("home_claude_missing"), _style("warning"))
        if status.models is None and status.model is None:
            routing = (
                (_say("status_unread_bar"), _style("warning"))
                if status.problem
                else (_say("status_reading"), _style("muted", "italic"))
            )
        elif status.model:
            model_room = (
                width
                - mode_cells
                - (cell_len(sep[0]) if mode else 0)
                - cell_len(
                    f"{pill} {sep[0]}{delegation[0]}" + _say("status_first", model="")
                )
            )
            model = _on_server(status.model, status.first_url)
            if cell_len(model) > model_room:
                model = status.model
            if cell_len(model) > model_room:
                model = model.rsplit("/", 1)[-1]
            if cell_len(model) > model_room:
                model = _say(
                    "name_cut",
                    shown=set_cell_size(model, max(0, model_room - 1)).rstrip(),
                )
            routing = (
                _say("status_first", model=model),
                _style("secondary", "bold"),
            )
        elif status.models and status.runnable_models == 0:
            routing = (_say("home_no_runnable"), _style("warning", "bold"))
        elif status.models:
            routing = (
                _say(
                    "status_auto",
                    count=_count(status.runnable_models or status.models, "model"),
                ),
                _style("secondary", "bold"),
            )
        else:
            routing = (_say("status_none"), _style("primary", "bold"))
        # Keep the most detailed receipt that fits between the bar's margins.
        local_cells = 0 if self._cloud else cell_len(f"{pill} {routing[0]}")
        room = width - mode_cells - local_cells - cell_len(delegation[0])
        # One gap between each two parts: Local/Cloud, the local model (Local
        # only), delegation and the last run.
        gaps = (1 if mode else 0) + (0 if self._cloud else 1) + 1
        last = ""
        for receipt in (self._last_run, self._last_run_short):
            gap_room = room - cell_len(receipt)
            if receipt and gap_room >= 2 * gaps:  # every gap at least two cells
                if gap_room < gaps * cell_len(sep[0]):
                    sep = ("  ", sep[1])
                last = receipt
                break
        # Cloud mode leaves out the local model: the next task does not go there.
        local = [(f"{pill} ", _style("success" if on else "muted")), routing, sep]
        parts: list[tuple[str, str]] = [
            *((mode, sep) if mode else ()),
            *(() if self._cloud else local),
            delegation,
        ]
        line = Text.assemble(*parts)
        if last:
            line.append(sep[0], style=sep[1])
            line.append(last, style=_style("accent"))
        if self._active_task is not None and self._step:
            line.append(sep[0], style=sep[1])
            line.append(
                _say(
                    "debug_step_status",
                    step=self._step,
                    seconds=int(time.monotonic() - self._step_started),
                ),
                style=_style("warning", "bold"),
            )
        if self._active_task is None:  # while one runs, the live line says so
            room = width - line.cell_len - len(sep[0])
            hint = KeyFooter().render("main", room)
            if hint.plain:
                line.append(sep[0], style=sep[1])
                line.append_text(hint)
        self._main().query_one("#status", Static).update(line)

    async def undo_removal(self) -> Text | None:
        """Put the last removal back as it was (AC27)."""
        undo = self.removal_undo
        if self._undo is None or undo is None or not self.can_undo():
            self.toast(_say("undo_nothing"), "info")
            return None
        snapshot, _, what, delegated, removal = self._undo
        self._undo = None
        try:
            in_cloud = await asyncio.to_thread(
                HandlerSetupUndoRemoval().handle,
                undo,
                snapshot,
                lambda name: _lazy(_CLOUD_SYNC).cloud_follows(name, undoes=removal),
            )
            problem = "undo_changed"
        except Exception:
            _LOG.warning("the removal was not undone", exc_info=True)
            in_cloud, problem = None, "undo_failed"
        await self._refresh_status()
        if in_cloud is None:
            self.toast(_say(problem), "error")
            return Text(_say(problem), style=_style("warning"))
        if delegated and not self.delegation_on:
            await self.apply_delegation(
                ModelTuiDelegationChoice(
                    on=True, commands=tui_design().delegation.enable
                )
            )
        self.toast(_say("undo_done", what=what), "success")
        return with_cloud_lines(
            Text(_say("undo_done", what=what), style=_style("success")), in_cloud
        )

    def get_system_commands(self, screen: Screen[object]) -> Iterable[SystemCommand]:
        """ctrl+p lists the customer commands and Themes, nothing of Textual's own."""
        design = tui_design()
        for path in design.customer_commands:
            name = " ".join(path)
            yield SystemCommand(
                f"/{name}",
                design.palette.hints.get(path[0], ""),
                partial(self._palette_run, f"/{name}"),
            )
        yield SystemCommand(
            design.palette.themes_title,
            design.palette.themes_help,
            self.action_change_theme,
        )

    def action_change_theme(self) -> None:
        """Themes: a list that previews each theme as it is highlighted."""
        self.push_screen(ThemePickScreen())

    def action_slash_menu(self) -> None:
        """ctrl+p opens the onex / menu: the same rows in the same order as /
        (Amendment 23, item 34). From a page it closes the page first; over a
        dialog or the sign-in it does nothing."""
        screen = self.screen
        if isinstance(screen, _TabbedScreen):
            self._menu_from = screen.TAB
            screen.close_page()
        elif isinstance(screen, SettingsScreen | PrivacyScreen):
            settings = isinstance(screen, SettingsScreen)
            self._menu_from = "settings" if settings else "privacy"
            screen.dismiss(None)
        elif screen is not self._main():
            return
        else:
            self._menu_from = ""
        # The keys after it are for the menu: this one is at work until it is up (K7).
        self._at_work, self._at_part = events.Key("ctrl+p", None), None
        self.call_after_refresh(self._open_slash_menu)

    async def _palette_run(self, text: str) -> None:
        """A command chosen from ctrl+p runs as if it had been typed."""
        prompt = self._main().query_one("#prompt", Input)
        await self.on_input_submitted(Input.Submitted(prompt, text))

    @on(OptionList.OptionSelected, "#palette")
    def _row_clicked(self) -> None:
        self.action_complete()
        self.query_one("#prompt", Input).focus()

    def action_escape(self) -> None:
        """Esc closes the palette, or else cancels the running task."""
        palette = self.query_one("#palette", _CommandMenu)
        if palette.display:
            palette.shown(False)
            prompt = self.query_one("#prompt", Input)
            page, self._menu_from = self._menu_from, ""
            if page:  # ctrl+p from a page: back to it, the task kept
                prompt.value, self._before_menu = self._before_menu, ""
                self._layout()
                self.change_page(partial(self._shortcut, page))
                return
            if prompt.value.strip() == "/":  # only the key that opened it
                # ctrl+p over typed words gives them back (item 34).
                prompt.value, self._before_menu = self._before_menu, ""
                prompt.cursor_position = len(prompt.value)
            self._layout()
        else:
            self.cancel_task()

    def action_interrupt(self) -> None:
        """Ctrl+C cancels the running task (AC29). While a page's own job runs (a
        model test, key save, model add, Docker or dashboard job) it asks "Stop it
        and quit?" first (AC39), and so it does while an update loads behind its line
        (AC228); with nothing running it quits."""
        job = self._update
        if isinstance(self.screen, UpdateWindow):
            self.screen.action_leave()
        elif self.busy():
            self.cancel_task()
        elif isinstance(self.screen, QuitWhileBusyScreen):
            return
        elif any(getattr(screen, "_busy", False) for screen in self._screen_stack):
            self.push_screen(QuitWhileBusyScreen(), self._quit_if_chosen)
        elif job is not None and job.runs:
            question = QuitWhileBusyScreen("quit_update_question")
            self.push_screen(question, self._quit_if_chosen)
        else:
            self.exit(0)

    def _debug_hear(self, line: str) -> None:
        """One log line the delegate command wrote: the drawer shows it and its
        first words become the current step (never a second source of events)."""
        if not line.strip():
            return
        now = time.monotonic()
        seconds = int(now - self._task_started)
        self._debug_lines.append(_say("debug_log_line", seconds=seconds, line=line))
        step = line.split(":", 1)[0].strip()
        if self._progress is None and 0 < len(step) <= 40:
            self._step = step
            self._step_started = now
        self._render_drawer()
        self._render_status()

    def _start_task(
        self, work: Callable[[], Awaitable[object]], *, verb: str = ""
    ) -> None:
        """Run ``work``. It is the function, not its coroutine: onex may close before the
        first step, and Python would say it was never awaited (K9)."""
        #: What the live line says instead of a delegated task's words.
        self._task_verb = verb
        self._task_started = time.monotonic()
        self._debug_lines = []
        self._step = ""
        self._progress = None
        self._ticker = self.set_interval(1, self._render_status)
        activity = tui_design().activity
        self._spinner = self.set_interval(activity.frame_seconds, self._render_activity)
        self._render_activity()
        self._main().query_one("#activity", Static).display = True
        self.fit_log()
        # The live line is the spinner in place; this adds the job chip (AC27).
        slow = _slow_job(self._main(), "job_working", lambda: None)
        self._task_begun = False
        worker: Worker[None] = self.run_worker(
            partial(self._guarded, work, slow),
            group="task",
            exclusive=True,
            exit_on_error=False,
        )
        # Work that waits for nothing, such as a refused follow-up, has ended by now:
        # Textual runs a task at once as far as it goes (Python 3.12 and later).
        self._active_task = None if worker.is_finished else worker
        self._render_status()

    async def _guarded(
        self, work: Callable[[], Awaitable[object]], slow: SlowJob
    ) -> None:
        self._task_begun = True
        try:
            await work()
        except asyncio.CancelledError:
            seconds = int(time.monotonic() - self._task_started)
            self._write(
                Text(
                    f"{tui_design().glyphs.cancelled} "
                    + _say("task_cancelled", seconds=seconds),
                    style=_style("warning"),
                )
            )
            raise
        finally:
            slow.stop()
            self._step = ""
            if self._ticker is not None:
                self._ticker.stop()
            if self._spinner is not None:
                self._spinner.stop()
                self._spinner = None
            self._main().query_one("#activity", Static).display = False
            self._main().query_one("#output", OutputPane).unchecked("")
            self.fit_log()
            self._active_task = None
            if self.is_running:
                # What another window changed meanwhile shows at once, the person
                # together with the environment (OMN-27629 AC13).
                self.sync_gate(glance=True)
                self._recheck_cloud()
            self._render_status()
            if self.kept_task is not None:
                self.call_after_refresh(self._run_kept_task)

    def run_sign_in(self, screen: ProtocolSignIn, argv: tuple[str, ...]) -> None:
        self._start_task(
            partial(screen.sign_in, self._runner, argv),
            verb=self._sign_in_verb("login"),
        )

    def _gate(self) -> SignInScreen | None:
        gates = [s for s in self._screen_stack if isinstance(s, SignInScreen)]
        return gates[-1] if gates else None

    def gated(self) -> bool:
        """Whether the sign-in screen is up (OMN-25070)."""
        return self._gate() is not None

    def _watch_gate(self) -> None:
        """The timed look: one that finds nobody decides nothing."""
        self.sync_gate(glance=True)

    #: What the last look at the stored sign-in found; None before the first.
    _seen: ModelSetupAccountSeen | None = None

    def sync_gate(self, *, again: bool = False, glance: bool = False) -> None:
        """Show the sign-in screen while nobody is signed in, and close it after.

        The stored sign-in decides, not the status: a kept status may be old. What
        another window changed is shown too (OMN-27629 AC13). A ``glance`` that finds
        nobody is not enough to open the screen: a second look decides.
        """
        if not self.screen_stack:
            return
        account, kind = _sign_in_says(who_and_how, UNREADABLE)
        start_screen_next = account is None and sign_in_required() and not self.gated()
        step = self.account_watch.handle(
            ModelSetupAccountLook(
                environment=run_environment()[0],
                account=account,
                seen=self._seen,
                shown_environment=self._environment[0],
                status=self._status,
                status_read=self._status_read,
                busy=self.busy(),
                again=again,
                glance=glance,
                kind=kind,
                start_screen_next=start_screen_next,
            )
        )
        self._seen = step.seen
        if step.notice:
            self.toast(_say(step.notice), "info")
        self.gate_notice = step.gate_notice or self.gate_notice
        if step.show_account:
            self.show_account(account)
        if step.recheck_cloud:
            self._recheck_cloud()
        if step.draw:
            self._render_status()
            self._render_next_step()
        self._draw_who()
        if step.tell_settings:
            for screen in self.screen_stack:
                if isinstance(screen, SettingsScreen):
                    screen.follow(step.tell_settings)
        if step.look_again:
            self.set_timer(0.5, partial(self.sync_gate, again=True))
        elif start_screen_next:
            self.push_screen(SignInScreen())
        elif (
            account is not None
            and isinstance(self.screen, SignInScreen)
            and not self.screen.again
        ):
            self.screen.dismiss()
        self._bring_back()

    def _bring_back(self) -> None:
        """Show what was kept over a restart, once whose it is can be told."""
        if self.kept is None or not self.screen_stack:
            return
        if bring_back(self, self.kept):
            kept, self.kept = self.kept, None
            if kept.note:
                self.toast(kept.note, "warning")
            elif kept.version and kept.version != _version():
                self.toast(_say("update_done", version=_version()), "success")
            if self._status_read:
                self.call_after_refresh(self._run_kept_task)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Behind the sign-in screen no app key works but leaving and cancelling."""
        # The window /update opens over it, and is answered with keys too.
        answering = isinstance(self.screen, UpdateWindow)
        if self.gated() and not answering and action not in ("interrupt", "quit"):
            return False
        return super().check_action(action, parameters)

    def on_resize(self, event: events.Resize) -> None:
        # Textual keeps the new size after this handler, so the page is laid out
        # next: here it would be for the size before (OMN-26620 AC199).
        self.call_next(self._layout)
        self._render_status(event.size.width)

    async def action_show_help(self) -> None:
        await self._shortcut("help")

    def _in_dialog(self, key: str) -> bool:
        """A form or picker is open: its own widgets get the arrow and Tab keys."""
        if len(self.screen_stack) < 2:
            return False
        focused = self.focused
        if key == "tab" and isinstance(self.screen, _TabbedScreen):
            self.screen.action_tab(1)  # /config, /model, /delegation: next tab
        elif key == "tab":
            self.screen.focus_next()
        elif isinstance(focused, OptionList):
            getattr(focused, f"action_cursor_{key}")()
        elif key in ("up", "down") and isinstance(self.screen, _TabbedScreen):
            self.screen.action_field(-1 if key == "up" else 1)
        elif key in ("up", "down"):
            self.screen.focus_previous() if key == "up" else self.screen.focus_next()
        return True

    def action_palette_down(self) -> None:
        if self._in_dialog("down"):
            return
        palette = self.query_one("#palette", OptionList)
        if palette.display:
            palette.action_cursor_down()
        else:
            self._recall_entry(+1)

    def action_palette_up(self) -> None:
        if self._in_dialog("up"):
            return
        palette = self.query_one("#palette", OptionList)
        if palette.display:
            palette.action_cursor_up()
        else:
            self._recall_entry(-1)

    def action_toggle_cloud(self) -> None:
        """Shift+tab: Local or Cloud on the prompt; in a form, the previous field."""
        if len(self.screen_stack) >= 2:
            if isinstance(self.screen, _TabbedScreen):
                self.screen.action_tab(-1)
            else:
                self.screen.focus_previous()
            return
        if not self._cloud:
            blocked = self._cloud_blocked()
            if blocked is not None:  # OMN-27629: stays Local, says why and the fix
                self.toast(blocked, "warning")
                self._render_status()
                return
        self._cloud = not self._cloud
        # S1: Claude Code's prompts follow this choice
        with contextlib.suppress(OSError):
            save_cloud(self._cloud)
        said = (
            _say("cloud_on", where=self._cloud_where())
            if self._cloud
            else _say("cloud_off")
        )
        self.toast(said, "info")
        self._render_status()

    def _recheck_cloud(self) -> None:
        """Cloud stays on only while it can run (OMN-27629 E6, E11, E14): after a
        status read, an environment switch or a task, Local comes back with one line
        saying why. A task that runs finishes first (E14)."""
        self._environment = run_environment()
        why = cloud_blocker() if self._cloud and not self.busy() else None
        if why is None:
            return
        self._cloud = False
        if why == CLOUD_SIGN_IN_FIRST:
            why = "cloud_off_signed_out"
        self.toast(_say(why, where=self._cloud_where()), "warning")
        self._render_status()

    def action_cloud_task_type(self) -> None:
        """Ctrl+t on the prompt: the next cloud task type."""
        if not self._cloud and len(self.screen_stack) < 2:  # AC42: Local keeps Auto
            self.toast(_say("cloud_type_local"), "info")
        if len(self.screen_stack) >= 2 or not self._cloud:
            return
        self._cloud_result_type = ""
        self._cloud_type = next_task_type(self._cloud_type, self._cloud_types)
        self.toast(_say("cloud_type_set", task_type=self._cloud_type), "info")
        self._render_status()

    def action_complete(self) -> None:
        if self._in_dialog("tab"):
            return
        command = self.query_one("#palette", _CommandMenu).chosen()
        if not self._take_file() and command:
            prompt = self.query_one("#prompt", Input)
            prompt.value = f"/{command} "
            prompt.cursor_position = len(prompt.value)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "prompt":  # #key and #url bubble up from a tab
            return
        if self._take_file():  # the task goes with the next enter
            return
        # A command was chosen: esc has no page to go back to, but /update has. The words
        # that were typed before ctrl+p stay (AC232).
        self._came_from, self._menu_from = self._menu_from, ""
        before, self._before_menu = self._before_menu, ""
        await self._run_prompt(event.value)
        if before and not event.input.value:
            event.input.value = before
            event.input.cursor_position = len(before)

    async def run_typed(self, value: str) -> None:
        """Run what was typed on the sign-in screen: only /update and quit run."""
        await self._run_prompt(value)

    async def _run_prompt(self, value: str) -> None:
        """Run what was typed at the prompt: a task or a /command."""
        if self.gated() and not self._allowed_while_gated(value.strip()):
            return
        text = self._palette_choice(value.strip())
        if _quits(text):
            text = "/quit"
        prompt = self.query_one("#prompt", Input)
        prompt.value = ""
        self.action_close_palette()
        if not text:
            return
        self._history.append(text)
        self._recall = len(self._history)
        self._main().query_one("#output", OutputPane).follow()
        if not text.startswith("/"):
            # A task ends the welcome; a /command that opens a screen keeps it.
            self._finish_welcome()
            if self._active_task is not None:
                self._write(
                    Text(
                        _say("task_running"),
                        style=_style("warning"),
                    )
                )
                return
            if self._cloud:  # OMN-27629 C1: the task goes to the cloud
                blocked = self._cloud_blocked()
                if blocked is not None:  # E7: nothing is sent; Local comes back
                    self._write(task_echo_renderable(text), kind="user")
                    self._write(warning_text(blocked))
                    self._cloud = False
                    self._render_status()
                    return
                self._start_task(
                    partial(self._cloud_delegate, text),
                    verb=tui_design().activity.steps.cloud,
                )
                return
            if self._status_read and self._status.models == 0:
                # Nothing to delegate to: say so, never the engine's error, and go
                # where a model is added (AC191).
                self._write(task_echo_renderable(text), kind="user")
                await self._keep_task(text)
                return
            self._start_task(partial(self._delegate, text))
            return
        try:
            words = shlex.split(text[1:])
        except ValueError as error:
            self._write(
                Text(
                    plain_message(
                        error,
                        what="read that command",
                        next_step="Type /help for commands.",
                    ),
                    style=_style("warning"),
                )
            )
            return
        shortcut = tui_design().shortcut_for(words)
        if shortcut is not None:
            if shortcut.action == "help":  # printed text needs the room
                self._finish_welcome()
            await self._shortcut(shortcut.action)
            return
        entry = self._resolve(words)
        if entry is None or not _is_customer_command(entry.path):
            # A real onex CLI command is sent to the terminal with all its
            # words; only a word that is no command is unknown (orchestrator
            # 2026-12-06, after screen review R1-19).
            self._finish_welcome()  # the answer needs the room, as a page does
            if (entry is not None) or self._names_a_command(words):
                self._write(_say("not_a_tui_command", command=" ".join(words)))
            else:
                self._write(_say("no_match", command=" ".join(words[:1])))
            return
        self._finish_welcome()  # /doctor and the like print a page: it needs the room
        if self._active_task is None and not entry.needs_terminal:
            # OMN-26611 AC2: the command runs as the task does, so the one busy
            # sign (the live line, seconds and "esc cancel") shows its step and
            # Esc ends it; a command that needs the terminal, or one typed while
            # a task runs, keeps running here.
            self._start_task(
                partial(self._run, entry, tuple(words)),
                verb=_say("step_command", command=" ".join(words)),
            )
            return
        await self._run(entry, tuple(words))

    async def _run(self, entry: ModelTuiCommand, argv: tuple[str, ...]) -> None:
        is_page = entry.path == ("doctor",) and not entry.needs_terminal
        if not is_page:  # a page is the answer; the command echo is noise
            echo = _say("command_echo", command=shlex.join(argv))
            self._write(Text(echo, style=_style("muted")))
        if is_page:
            json_argv = argv if "--json" in argv else (*argv, "--json")
            collected: list[str] = []
            code = 0
            raw_output = ""
            runner = self._runner
            by_command = getattr(runner, "_by_command", {}) or {}
            lines_attr = getattr(runner, "_lines", None)
            captured_attr = getattr(runner, "_captured", None)
            if captured_attr in (None, ""):
                captured_attr = getattr(runner, "captured", None)
            # Prefer an invocation the test/runner has data for.
            if json_argv[:2] in by_command:
                chosen_argv = json_argv
            elif argv[:2] in by_command or lines_attr:
                chosen_argv = argv
            elif captured_attr not in (None, ""):
                chosen_argv = json_argv
            else:
                chosen_argv = json_argv
            if (
                captured_attr not in (None, "")
                and chosen_argv == json_argv
                and not lines_attr
                and json_argv[:2] not in by_command
                and argv[:2] not in by_command
            ):
                got = await runner.capture(json_argv)
                code, out, err = got if isinstance(got, tuple) else (0, str(got), "")
                raw_output = out if out else err
                code = code if isinstance(code, int) else 0
            else:
                code = await runner.stream(chosen_argv, collected.append)
                raw_output = "\n".join(collected)
            # leave room for the output's padding so a title row never wraps
            width = max((getattr(self.size, "width", 0) or 0) - 6, 74)
            parsed = DoctorPage.parse(raw_output)
            if parsed is None and _shows_as_lines(raw_output, code):
                for line in raw_output.splitlines():
                    self._write(Text(line))
                return
            if parsed is None:
                # A23 f3 item 7: the plain message, never the raw lines or "exit N".
                if raw_output.strip():
                    _LOG.warning("raw page output hidden: %s", raw_output)
                for line in render_doctor_page(
                    text=raw_output, raw=raw_output, width=width
                ):
                    self._write(Text(str(line)))
                return
            read = self._selection
            lines = render_doctor_page(
                text=raw_output,
                raw=raw_output,
                width=width,
                models=read.entries if read is not None else None,
                label=_label,
            )
            if raw_output.strip():
                _LOG.warning("raw page output hidden: %s", raw_output)
            pane = self._main().query_one("#output", OutputPane)
            before = len(pane.blocks)
            for line in lines:
                self._write(Text(str(line)))
            # A23 f3 item 1: open at the summary, not at the last row. The
            # anchor is let go once the page is laid out, or it takes the view
            # back to the end (as /help does).
            self.call_after_refresh(self._open_page_at_top, pane, before)
            return  # the page's own summary says what failed; no exit line
        if entry.needs_terminal:
            code = self._in_terminal(argv)
        else:
            code = await self._runner.stream(argv, self._emit)
        if code:
            self._write(_say("exit_code", code=code))
        if entry.path[:1] in _SWITCH_GROUPS:
            self._forget_delegation()
        if entry.path[:1] in _STATE_GROUPS:
            self.run_worker(self._refresh_status(), exclusive=True, group="status")

    async def open_tab(self, name: str) -> None:
        """Open /config, /model or /delegation from the main screen."""
        await self._shortcut(name)

    async def sign_out(self) -> None:
        """/logout, as Settings' Sign out button runs it (A23 item 38)."""
        await self._shortcut("logout")

    async def tab_screen(self, name: str) -> Screen[object]:
        """The /config, /model or /delegation screen. After the first read it
        opens at once from the setup as last read, then refreshes it."""
        if name == "themes":  # it needs no model read
            return self._build_tab(name, self._selection or ModelTuiSelection())
        cached = self._selection
        if cached is None:
            # Not read yet (the CLI takes seconds): open now and fill in
            # when the read lands, so keys pressed meanwhile reach the tab.
            opening = self._build_tab(name, ModelTuiSelection())
            if isinstance(opening, _TabbedScreen):
                opening.reading = True
            self.run_worker(self._fill_when_read(opening), group="first-read")
            self._shown = True
            return opening
        screen = self._build_tab(name, cached)
        fresh = time.monotonic() - self._read_at < tui_design().fresh_seconds
        # Models always reads again: a test can have failed since the setup was
        # last read, and a failed model is never numbered (AC73, AC97).
        if self._shown or not fresh or name == "model":
            self.call_after_refresh(self._refresh_tab, screen)
        self._shown = True
        return screen

    async def _fill_when_read(self, screen: Screen[object]) -> None:
        selection = await self._first_selection()
        if not isinstance(screen, _TabbedScreen):
            return
        # A page that is not on the screen yet keeps it until it is; one that was
        # closed meanwhile needs it no more.
        if screen in self.screen_stack or not screen.is_mounted:
            screen.selection_read(selection)

    def _refresh_tab(self, screen: Screen[object]) -> None:
        if isinstance(screen, _TabbedScreen):
            screen.refresh_selection()

    def _build_tab(self, name: str, selection: ModelTuiSelection) -> Screen[object]:
        if name == "config":
            return cast(
                Screen[object],
                ProvidersScreen(
                    self._runner,
                    self._list_models,
                    self._read_server,
                    selection,
                ),
            )
        if name == "delegation":
            # The AC7 seed is for the status bar; a tab opened before a read
            # landed still sees no state (review 2026-11-15).
            seeded = self._status if self._status_read else None
            return cast(
                Screen[object],
                DelegationScreen(
                    selection,
                    None if seeded is None else seeded.delegation,
                    None if seeded is None else seeded.hooks,
                ),
            )
        if name == "dashboard":
            return cast(Screen[object], DashboardScreen(selection))
        if name == "docker":
            return cast(Screen[object], DockerScreen(selection))
        if name == "themes":
            return cast(Screen[object], ThemeScreen(selection))
        if name == "resume":
            return cast(Screen[object], ResumeScreen(selection))
        return cast(
            Screen[object],
            ModelPickScreen(selection, self._runner, self._list_models),
        )

    async def open_add_models(
        self,
        provider: str | None = None,
        *,
        url: str | None = None,
        key: SecretStr | None = None,
        tested: TestedCatalog | None = None,
    ) -> None:
        """The Model tab's add-models screen on ``provider``, in place of the open
        tab: its models are read there, with ``key``, its saved key or ``url``
        (operator 2026-11-26: "when we add api key models fetch in model tab")."""
        parent = self.screen
        window = provider is not None
        screen_type = ProviderModelsScreen if window else SetupScreen
        screen = screen_type(
            self._runner,
            self._list_models,
            self._load_index,
            self._read_server,
            self._selection or ModelTuiSelection(),
            provider=provider,
            url=url,
            key=key,
            stored_key=self._stored_key,
            tested=tested,
        )
        if self._selection is None:  # not read yet: fill in when it lands
            screen.reading = True
            self.run_worker(
                self._fill_when_read(cast(Screen[object], screen)), group="first-read"
            )
        if self.gated():
            return  # signed out meanwhile: nothing takes the sign-in's place
        if window:
            await self.push_screen(
                screen,
                lambda _: (
                    parent.show_again(screen.ended)
                    if isinstance(parent, ProvidersScreen) and parent.is_mounted
                    else None
                ),
            )
        elif len(self.screen_stack) < 2:
            await self.push_screen(screen)
        else:
            await self._swap(screen)
        self.tab_pending = None

    async def _swap(self, screen: Screen[Any]) -> None:
        """``screen`` in place of the open page, to the end even when the next page
        change cancels this one: the app waits for it as well, and would end (K4)."""
        await asyncio.shield(self.switch_screen(screen))

    async def switch_tab(self, name: str) -> None:
        """Swap the open tab for another: the next one is read first, so the
        main screen never shows between them (OMN-23413)."""
        if name == "dashboard" and self.must_sign_in():
            self._toast(
                Text(_say("dashboard_signed_out"), style=_style("warning")), ok=False
            )
            if self.tab_pending == name:
                self.tab_pending = None
            if isinstance(self.screen, _TabbedScreen):
                self.screen.still_here(_say("dashboard_signed_out"))
            return
        screen = await self.tab_screen(name)
        if self.gated():
            return  # signed out meanwhile: nothing takes the sign-in's place
        if len(self.screen_stack) < 2:
            # Esc closed the tab while the next was read: the main screen is on
            # top, and switch_screen would pop it (OMN-26613). Open, not swap.
            await self.push_screen(screen)
        else:
            await self._swap(screen)
        if self.tab_pending == name:
            self.tab_pending = None

    def refresh_status_soon(self) -> None:
        """Read the status again, for a screen that changed the sign-in."""
        self.run_worker(self._refresh_status(), exclusive=True, group="status")

    async def _sign_in_command(self, command: str) -> None:
        """/login and /logout run `onex login` and `onex logout` (OMN-25070).

        As a task: a sign-in waits minutes for the browser, and meanwhile the app
        takes keys and Esc or Ctrl+C cancels it.
        """
        if self._active_task is not None:
            self._write(warning_text(_say("task_running")))
            return
        if command == "login" and not self.signed_out():
            account = self._status.account or signed_in_account() or ""
            self.push_screen(SignedInScreen(account), self._sign_in_again)
            return
        if command == "login":
            # OMN-27629: the sign-in screen shows the browser link and the code;
            # a task on the prompt showed only "Signing in…".
            self.push_screen(SignInScreen(again=True, replaces=False))
            return
        self._start_task(
            partial(self._run_sign_in, command), verb=self._sign_in_verb(command)
        )

    def _sign_in_again(self, choice: str | None) -> None:
        if choice == "again":
            self.push_screen(SignInScreen(again=True))
        elif choice == "stay":
            self.offer_stay_signed_in()  # the same offer as after a sign-in

    def offer_stay_signed_in(self) -> None:
        """After a short sign-in, offer the long-lived one (OMN-27629 AC15); nothing for any other."""
        account = signed_in_account()
        if account is None or not stay_signed_in_offered():
            return
        self.push_screen(StaySignedInScreen(account=account), self._stay_signed_in)

    def _stay_signed_in(self, yes: bool | None) -> None:
        if yes:
            self.push_screen(SignInScreen(again=True, replaces=False, token=True))

    async def _run_sign_in(self, command: str) -> None:
        self._seen = signs_here(self._seen, command)
        ended = await self.sign_command.handle(
            ModelSetupSignCommand(command=command),
            self._runner,
            _log_failed_command,
            _sign_in_cause,
        )
        if ended.outcome == "failed":
            self._finish_welcome()
            again = self.sign_command_failed(command)
            words = _say(ended.words_again if again else ended.words)
            self._write(warning_text(words))
            self.toast(words, "error")
        else:
            self.sign_command_worked(command)
            if ended.outcome == "unconfirmed":
                self._say_unconfirmed_logout(ended.words)
            else:
                self.toast(_say(ended.words), "success")
        self.refresh_status_soon()
        self.sync_gate()

    def _say_unconfirmed_logout(self, notice: str) -> None:
        """Say that the server did not confirm a sign-out, where it will be read:
        the log, and the sign-in screen that covers it (OMN-25070 AC9)."""
        words = _say(notice)
        self._finish_welcome()
        self._write(warning_text(words))
        gate = self._gate()
        if gate:  # the stored sign-in went before the command ended
            gate.say(words)
        else:
            self.gate_notice = notice
        self.toast(words, "warning")

    async def _shortcut(self, action: str) -> None:
        if action == "update":
            self._open_update()
            return
        if action == "metering":  # the numbers no page shows (AC206)
            self._finish_welcome()
            self._write(task_echo_renderable("/metering"), kind="user")
            self.run_worker(self._print_metering(), exclusive=True, group="metering")
            return
        if action == "dashboard" and self.must_sign_in():
            # AC10: signed out, the dashboard opens nothing and says what to do.
            self._write(warning_text(_say("dashboard_signed_out")))
            return
        if action in ("login", "logout"):
            await self._sign_in_command(action)
            return
        if action == "settings":
            await self.push_screen(SettingsScreen())
            return
        if action == "privacy":
            await self.push_screen(PrivacyScreen())
            return
        if action == "feedback":
            self._finish_welcome()
            self._write(task_echo_renderable("/feedback"), kind="user")
            _: Worker[None] = self.run_worker(
                self._open_feedback, exclusive=True, group="feedback"
            )
            return
        if action == "quit":
            self.exit(0)
        elif action == "help":
            pane = self._main().query_one("#output", OutputPane)
            first = len(pane.blocks)
            self._write(help_renderable(self._matches("")))
            # Open at the top: the sentence and the first command. The anchor
            # is let go once the block is laid out, or it takes the view back
            # to the end.
            self.call_after_refresh(self._open_page_at_top, pane, first)
        elif action == "debug":
            self.action_toggle_debug()
        elif action == "clear":  # and there is nothing to follow up on (AC201)
            self.query_one("#output", OutputPane).clear()
            self._talk = Talk()
            self.query_one(
                "#prompt", Input
            ).placeholder = tui_design().prompt_placeholder
            self._last_run = self._last_run_short = ""  # nothing is left to copy
            self._render_status()
        elif action in {spec.id for spec in tui_design().tabs} | {
            "themes",
            "resume",
        }:
            # A tab stays open until Esc; its actions run while it is open.
            screen = await self.tab_screen(action)
            if not self.gated():
                await self.push_screen(screen)

    async def _open_feedback(self) -> None:
        """Have the browser open a new issue in which this onex and its system are filled
        in. onex itself sends nothing (AC226)."""
        page = system_programs.issue_page()
        used = _say(
            "feedback_used",
            version=_version() or "?",  # run from its source
            system=system_programs.system_name(),
            width=self.size.width,
            height=self.size.height,
        )
        form = {
            "title": _say("feedback_title"),
            "body": _say("feedback_body", used=used),
        }
        address = f"{page}?{urlencode(form, quote_via=quote)}"
        opened = await on_daemon_thread(partial(system_programs.open_page, address))
        if not self.is_running:  # it was closed while the browser was opening
            return
        if opened:
            self._write(Text(_say("feedback_opened")))
            return
        by_hand = _say("feedback_by_hand", page=page, used=used)
        self._write(warning_text(by_hand))

    async def _print_metering(self) -> None:
        """Print what `onex metering` counts, so both views agree (AC48, AC206)."""
        line, role = "problem_metering", "warning"
        try:
            code, out, err = await asyncio.wait_for(
                self.capture_command(("metering", "--json")), _status_timeout()
            )
            found = None if code else parse_metering(out or err)
            if found is not None and (found.tasks or found.models):
                table = MeteringTable(found)
                output = self._main().query_one("#output", OutputPane)
                output.write(table, kind="facts", plain=table.plain)
                return
            if found is not None or (code and metering_never_used(f"{out}\n{err}")):
                line, role = "metering_empty", "muted"
        except Exception as error:  # a read is a convenience; say it plainly
            _LOG.warning("the usage read failed: %r", error)
        self._write(Text(_say(line), style=_style(role)))

    async def apply_setup(
        self,
        choices: tuple[ModelTuiSetupChoice, ...] | None,
        progress: Callable[[str], None] | None = None,
    ) -> Text | str | None:
        """Store each choice's models with `onex models add` (OMN-23413: only the
        models, so machine checks never block them).

        The command declares the models, then tests each with one real
        delegation and prints one result per model; ``progress`` hears each as
        it lands. A model whose test failed is still stored, and says so: the
        outcome is read from those results, not from the exit code alone.
        Nothing is written to the main screen; the outcome is returned for the
        open tab and pops up.
        """
        lines: list[Text] = []
        #: What the commands said about the cloud.
        said: list[str] = []
        all_ok = True
        refused_any = False
        #: Hosted providers' keys whose test just passed.
        passed: list[ModelSetupCloudKey] = []
        for choice in choices or ():
            stored = tuple(
                e.model_id
                for e in (self._selection.entries if self._selection else ())
                if e.provider == choice.provider and not e.server_url
            )
            added = await self.add_models.handle(
                ModelSetupAddModels(
                    provider=choice.provider,
                    label=_label(choice.provider),
                    hosted=_hosted(choice.provider),
                    argv=choice.models_argv(stored),
                    models=choice.models,
                    key=choice.key,
                ),
                self._runner,
                progress,
                self.cloud_end,
            )
            lines += added.lines
            said += added.in_cloud
            all_ok = all_ok and added.ok
            refused_any = refused_any or not added.saved
            if added.for_cloud:
                passed.append(added.for_cloud)
        await self._refresh_status()
        # A stored model is not chosen again on a retry, even if its test
        # failed; a choice the CLI refused stays chosen for the retry.
        self.setup_ok = bool(lines) and not refused_any
        #: Stored and every model's test passed: the add screen moves on.
        self.setup_passed = self.setup_ok and all_ok
        if not lines:
            return None
        outcome = Text("\n").join(lines)
        self._toast(outcome, ok=all_ok, fix="fix_test")
        outcome = with_cloud_lines(outcome, said)
        if passed:  # first: a small window shows only the top of it all
            in_cloud = await self.offer_in_cloud(passed, progress)
            outcome = Text("\n").join((*in_cloud, outcome))
        if self.setup_ok:
            await self.computer_on_page()
        return outcome

    async def offer_in_cloud(
        self,
        keys: Sequence[ModelSetupCloudKey],
        progress: Callable[[str], None] | None,
        on_its_way: Callable[[bool], None] | None = None,
    ) -> tuple[Text, ...]:
        """Offer keys that passed their test for cloud tasks too (OMN-27629 AC16)."""
        return await self.cloud_key.handle(
            ModelSetupCloudKeys(keys=tuple(keys)),
            lambda: _lazy(_CLOUD_SYNC).cloud_key_offers(),
            lambda words: self.push_screen_wait(KeyInCloudScreen(**words)),
            self._toast,
            progress,
            on_its_way,
        )

    async def computer_on_page(self) -> None:
        """After a change of the providers: the sentence of "On your computer", once for
        an account, before its first list leaves (OMN-28737 AC10)."""

        async def read(sentence: str) -> bool:
            answer = asyncio.get_running_loop().create_future()
            self.push_screen(ComputerOnPageScreen(sentence=sentence), answer.set_result)
            return bool(await answer)

        await self.on_page.handle(type(self).first_list, read)

    async def test_provider(self, provider: str, *, every: bool = False) -> Text:
        """One real delegation for ``provider``, as `onex models test` runs it,
        or with ``every`` one for each of its models, named connections
        included (OMN-26620 AC68); each result is one line (Y5)."""
        glyphs = tui_design().glyphs
        label = _label(provider)
        selected = (every and self._selection) or ModelTuiSelection()
        results: list[dict[str, object]] = []
        out = err = ""
        if provider not in selected.only_connected:
            flags = ("--each-model", "--json") if every else ("--json",)
            _, out, err = await self._runner.capture(
                ("models", "test", provider, *flags)
            )
            results += _json_rows(out)
        for owner, name, _ in selected.connections:
            if owner != provider:
                continue
            # The person asked for the test, which is what --yes stands for.
            _, out, err = await self._runner.capture(
                ("models", "test-connection", name, "--yes", "--json")
            )
            said = (_last_json_object(out) or {}).get("tests")
            if isinstance(said, list):
                results += [r for r in said if isinstance(r, dict)]
        results = [r for r in results if r.get("model") and r.get("status")]
        if every:  # a retest added nothing: it is said as the Models page says it
            return await self._retested(provider, results, err or out)
        if results:
            outcome = Text("\n").join(_tested_line(label, r) for r in results)
            ok = all(r.get("status") == "passed" for r in results)
        else:
            reason = plain_reason(_onex_message(out, err), tui_design().reason_chars)
            outcome = Text(
                f"{glyphs.failed} "
                + _say(
                    "test_failed", provider=label, reason=reason or _say("no_answer")
                ),
                style=_style("error"),
            )
            ok = False
        await self._refresh_status()
        self._toast(outcome, ok=ok, fix="fix_test")
        return outcome

    async def _finish_removal(
        self, outcome: Text, *, removed: bool, ok: bool, undoable: bool = False
    ) -> Text:
        if removed and self.delegation_on:
            # Check the actual remainder even if another session changed the selection.
            remaining = await self.load_selection()
            if not remaining.complete:
                await self._refresh_status()
                return Text.assemble(outcome, "\n", _say("delegation_models_unread"))
            if not models_that_can_run(remaining.entries):
                switched = await self.apply_delegation(
                    ModelTuiDelegationChoice(
                        on=False, commands=tui_design().delegation.disable
                    )
                )
                if undoable:
                    self._say_removal(outcome, ok=ok, undoable=True)
                return Text.assemble(outcome, "\n", switched) if switched else outcome
        await self._refresh_status()
        self._say_removal(outcome, ok=ok, undoable=undoable)
        if removed:
            await self.computer_on_page()
        return outcome

    async def test_models_of(self, provider: str) -> Text:
        """The Models page's test (OMN-26620 AC75): `onex models test`, said in
        the page's words. The provider's own text goes to the log only."""
        label = _label(provider)
        _, out, err = await self._runner.capture(
            ("models", "test", provider, "--each-model", "--json")
        )
        results = [r for r in _json_rows(out) if r.get("model") and r.get("status")]
        failed = [r for r in results if r.get("status") != "passed"]
        if failed or not results:
            _LOG.warning("model test: %s", failed or _last_line(out, err))
        await self._refresh_status()
        if not results:
            return self._warn(
                Text(
                    _say("model_not_tested_now", provider=label),
                    style=_style("warning"),
                )
            )
        done = _say("model_tested_every", provider=label)
        if any(why(str(r.get("reason"))) == "model_why_key" for r in failed):
            return self._warn(
                Text(f"{done} {_say('model_tested_key')}", style=_style("warning"))
            )
        if failed:  # amber on the page, never a red pop-up
            said = _say("model_tested_some", count=len(failed))
            return self._warn(Text(f"{done} {said}", style=_style("warning")))
        self._toast(done, ok=True)
        return Text(done, style=_style("muted"))

    async def _retested(
        self, provider: str, results: list[dict[str, object]], raw: str
    ) -> Text:
        """What testing every model came to; the provider's text is only logged."""
        label = _label(provider)
        failed = [r for r in results if r.get("status") != "passed"]
        if failed or not results:
            _LOG.warning("model test: %s", failed or raw)
        await self._refresh_status()
        if not results:
            return self._warn(
                Text(
                    _say("model_not_tested_now", provider=label),
                    style=_style("warning"),
                )
            )
        done = _say("model_tested_every", provider=label)
        if any(
            r.get("status") == "failed"
            and cli_config_page.why(str(r.get("reason")), _hosted(provider), _say)
            is None
            for r in failed
        ):
            return self._warn(
                Text(f"{done} {_say('model_tested_key')}", style=_style("warning"))
            )
        if failed:  # amber on the page, never a red pop-up
            said = _say("model_tested_some", count=len(failed))
            return self._warn(Text(f"{done} {said}", style=_style("warning")))
        self._toast(done, ok=True)
        return Text(done, style=_style("muted"))

    async def remove_provider(
        self,
        provider: str,
        url: str | None,
        *,
        allow_last: bool = False,
        entries: Sequence[ModelCatalogEntry] = (),
    ) -> Text:
        """`onex models remove`, the CLI's own remove. It refuses the last
        working provider unless the person confirmed that in the app's own
        window (``allow_last``); a refusal the app did not foresee is said in
        amber, and x again asks the last-provider question (amendment 15)."""
        glyphs = tui_design().glyphs
        label = _label(provider)
        argv = (
            "models",
            "remove",
            provider,
            *(("--url", url) if url else ()),
            *(("--allow-last",) if allow_last else ()),
        )
        # The Providers row can group entries from both backing stores.
        # Only remove the named connections included in the confirmed group.
        commands = (
            [argv] if not entries or any(not e.connection_id for e in entries) else []
        )
        owners = dict.fromkeys(e.connection_id for e in entries if e.connection_id)
        commands.extend(
            ("models", "remove-connection", owner, "--yes", "--json")
            for owner in owners
        )
        snapshot = await self._before_removal(provider, entries)
        any_removed = False
        code, out, err, in_cloud = 0, "", "", ""
        for command in commands:
            code, out, err = await self._runner.capture(command)
            if code:
                break
            any_removed = True
            in_cloud += err
        if code and not allow_last and _LAST_REFUSAL in (err or out or ""):
            self.last_refused = provider
            outcome = Text(
                _say("remove_last_retry", provider=label), style=_style("warning")
            )
            return self._warn(outcome)  # amber, never a red pop-up
        if code == 0:
            self.last_refused = None
            outcome = Text(
                f"{glyphs.done} " + _say("provider_removed", provider=label),
                style=_style("success"),
            )
        else:
            reason = plain_reason(_onex_message(out, err), tui_design().reason_chars)
            outcome = Text(
                f"{glyphs.failed} "
                + _say(
                    "remove_provider_failed",
                    provider=label,
                    reason=reason or _say("no_answer"),
                ),
                style=_style("error"),
            )
        part = self.cloud_end.handle(in_cloud)
        undoable = code == 0 and await self._keep_for_undo(snapshot, label, part)
        ended = await self._finish_removal(
            outcome, removed=any_removed, ok=code == 0, undoable=undoable
        )
        return with_cloud_lines(ended, part.lines)

    async def load_selection(self) -> ModelTuiSelection:
        """The selected models, read through the CLI's own JSON (no second engine)."""
        # Taken before the read, so a record saved during it is seen as newer.
        tests_stamp = await asyncio.to_thread(_tests_stamp)
        (
            (list_code, listed, list_said),
            (connection_code, connected, connection_said),
        ) = await asyncio.gather(
            self._runner.capture(("models", "list", "--json")),
            self._runner.capture(("models", "connections", "--json")),
        )
        damaged_start = _lazy(_SETTINGS_FILE).SETTINGS_UNREADABLE_START
        self.settings_damaged = next(
            (
                line.strip()
                for line in f"{list_said}\n{connection_said}".splitlines()
                if line.strip().startswith(damaged_start)
            ),
            None,
        )
        if (list_code or connection_code) and isinstance(
            self.screen, ProviderModelsScreen
        ):
            raise RuntimeError(_say("add_save_retry"))
        documents = _json_rows(connected)
        connections = documents[-1].get("connections") if documents else None
        raw_proofs = documents[-1].get("tests", []) if documents else []
        proofs = (
            [proof for proof in raw_proofs if isinstance(proof, dict)]
            if isinstance(raw_proofs, list)
            else []
        )
        rows = _json_rows(listed)
        # A partial read can still populate a page, but cannot authorize a switch.
        complete = (
            list_code == connection_code == 0
            and len(rows) == len([line for line in listed.splitlines() if line.strip()])
            and all("provider" in row and "set_up" in row for row in rows)
            and isinstance(raw_proofs, list)
            and len(raw_proofs) == len(proofs)
            and len(documents) == 1
            and isinstance(connections, list)
            and all(
                isinstance(c, dict)
                and isinstance(c.get("models"), list)
                and c.get("provider")
                for c in connections
            )
            and documents[-1].get("status", "ready") == "ready"
        )
        by_server = server_models(rows)
        index, *answers = await asyncio.gather(
            asyncio.to_thread(_safe_index, self._load_index),
            *(
                self._server_said(base, tuple(model for _, model in pairs))
                for base, pairs in by_server.items()
            ),
        )
        servers = {
            (provider, model, base): said[model]
            for (base, pairs), said in zip(by_server.items(), answers, strict=True)
            for provider, model in pairs
            if model in said
        }
        self._selection = selected_models(
            rows,
            [c for c in connections if isinstance(c, dict)]
            if isinstance(connections, list)
            else [],
            index,
            servers,
            tests=proofs,
        ).model_copy(update={"complete": complete, "tests_stamp": tests_stamp})
        self._read_at = time.monotonic()
        return self._selection

    async def apply_delegation(
        self, choice: ModelTuiDelegationChoice | None
    ) -> Text | str | None:
        """Run the switch's commands; the outcome goes to the log and is returned."""
        if choice is None:
            return None
        glyphs = tui_design().glyphs
        outcome: Text | str | None = None
        words = tui_design().delegation
        state = STATE_ON if choice.on else STATE_OFF
        failed = False
        restart = False
        document: dict[str, object] = {}
        for argv in choice.commands:
            code, out, err = await self._runner.capture(argv)
            document = _last_json_object(out) or {}
            restart |= bool(document.get("restart_note"))
            if code:
                failed = True
                reason = _delegation_fix(out, err, on=choice.on)
                # Operator report 2026-12-06: said once, in the card, in red.
                outcome = Text(f"{glyphs.failed} {reason}", style=_style("error"))
                break
        else:
            done = choice.done or (
                words.switched_on if choice.on else words.switched_off
            )
            if "skill" in document and choice.done is None:
                done = _say(f"delegation_toast_{state}")
            outcome = Text(f"{glyphs.done} {done}", style=_style("success"))
        if not failed:  # the Delegation tab's steps move on to the read
            for screen in self.screen_stack:
                if isinstance(screen, DelegationScreen):
                    screen.reading_state()
        await self._refresh_status()  # the open tab shows the state just read
        read = self._status.delegation
        if not failed and read in (STATE_OFF, "hook") and (read == "hook") != choice.on:
            # A23 item 26 (AC138) as amended by screen review R1-04: the command
            # made the switch and the read after it has not caught up. The
            # switch, heading, steps and words agree on what the command made,
            # and the user is asked to restart Claude Code.
            made = "hook" if choice.on else STATE_OFF
            self._show_status(self._status.model_copy(update={"delegation": made}))
            if outcome is not None:
                self._toast(outcome, ok=True)
            key = "delegation_restart_on" if choice.on else "delegation_restart_off"
            return Text(_say(key), style=_style("foreground"))
        if outcome is not None and failed:
            # Operator report 2026-12-06: the card says why; the toast only that.
            self.toast(
                _say(
                    "delegation_toast_not_on"
                    if choice.on
                    else "delegation_toast_not_off"
                ),
                "error",
                title=_say("toast_failed"),
            )
        elif outcome is not None:
            self._toast(outcome, ok=True)
        if (
            not failed
            and "skill" in document
            and isinstance(self.screen, DelegationScreen)
        ):
            return _say("delegation_restart") if restart else ""
        if restart and not failed and isinstance(outcome, Text):
            outcome.append("\n" + _say("delegation_restart"))
        return outcome

    async def claude_code(self) -> tuple[str, str]:
        """Whether Claude Code is installed and signed in, from setup's own check."""
        try:
            code, out, _ = await self._runner.capture(
                tui_design().delegation.claude_check
            )
        except Exception:  # a check that cannot run never blocks a Save
            return ("unknown", "")
        # The same read says whether delegation is on: shown when it landed; a
        # failed one leaves the state as last read (review 2026-11-15).
        delegation, hooks, _ = _delegation_read(code, out)
        if delegation != "unknown":
            self._show_status(
                self._status.model_copy(
                    update={"delegation": delegation, "hooks": hooks, "problem": None}
                )
            )
        return claude_code_state(_last_json_object(out))

    async def remove_model(
        self,
        entry: ModelCatalogEntry,
        *,
        whole: bool = False,
        last: bool = False,
    ) -> Text | str:
        """Remove one model through the CLI; the outcome goes to the log and is
        returned. ``whole`` removes its provider, whose only model it is."""
        argv: tuple[str, ...] = ("models", "remove", entry.provider)
        if whole:
            argv += ("--allow-last",) if last else ()
        else:
            argv += ("--model", entry.model_id)
            argv += ("--url", entry.server_url) if entry.server_url else ()
        if entry.connection_id:
            argv = (
                "models",
                "remove-connection",
                entry.connection_id,
                "--model",
                entry.model_id,
                "--yes",
                "--json",
            )
        snapshot = await self._before_removal(entry.provider, (entry,))
        code, out, err = await self._runner.capture(argv)
        glyphs = tui_design().glyphs
        named = _on_server(entry.model_id, entry.server_url)
        if code:
            # AC75: amber and one fix; the CLI's words go to the log.
            _LOG.warning("model not removed: %s", _last_line(out, err))
            # The hook may have changed while the removal ran.
            await self._refresh_status()
            if whole and not last and _LAST_REFUSAL in (err or out or ""):
                self.last_refused = entry.provider
                return self._warn(
                    Text(
                        _say("remove_last_retry", provider=_label(entry.provider)),
                        style=_style("warning"),
                    )
                )
            return self._warn(
                Text(_say("model_remove_refused", model=named), style=_style("warning"))
            )
        outcome = Text(
            f"{glyphs.done} "
            + _say("removed", model=named, provider=_label(entry.provider)),
            style=_style("success"),
        )
        part = self.cloud_end.handle(err)
        undoable = await self._keep_for_undo(snapshot, named, part)
        ended = await self._finish_removal(
            outcome, removed=True, ok=True, undoable=undoable
        )
        return with_cloud_lines(ended, part.lines)

    async def apply_model(self, picked: tuple[str, str, str]) -> Text | str:
        """Make a model first, or Auto; the outcome goes to the log and is returned."""
        provider, model, url = picked
        auto = not provider
        argv: tuple[str, ...] = (
            ("models", MODELS_FIRST, "--clear")
            if auto
            else (
                "models",
                MODELS_FIRST,
                provider,
                model,
                *(("--url", url) if url else ()),
            )
        )
        code, out, err = await self._runner.capture(argv)
        glyphs = tui_design().glyphs
        chosen = (
            tui_design().model_table.auto_label
            if auto
            else _say(
                "now_first", model=_on_server(model, url), provider=_label(provider)
            )
        )
        if code:
            # AC66: amber and one fix; the CLI's words go to the log.
            _LOG.warning("first model not changed: %s", _last_line(out, err))
            return self._warn(
                Text(
                    _say("model_first_refused", model=model.rsplit("/", 1)[-1]),
                    style=_style("warning"),
                )
            )
        outcome = Text(f"{glyphs.done} {chosen}", style=_style("success"))
        await self._refresh_status()
        self._toast(outcome, ok=True)
        await self.computer_on_page()
        # The command says on stderr how the cloud part ended (OMN-28737).
        return with_cloud_lines(outcome, self.cloud_end.handle(err).lines)

    async def _mark_not_working(self, raw: str, asked: object) -> None:
        """A task that failed on a refused key or an unreachable server marks
        its model Not working at once, through the record the `t` key writes, so
        the pages and routing agree (OMN-26620 AC115). Nothing else marks one:
        never a rate limit."""
        cause = marking_cause(raw)
        if cause is None:
            return
        model = str(asked or self._status.model or "")
        try:
            chosen = self._selection or await self.load_selection()
            entry = next((e for e in chosen.entries if e.model_id == model), None)
            if entry is None or entry.connection_id:
                return
            handler = _lazy(_SETUP_HANDLER).HandlerModelSetup()
            await asyncio.to_thread(
                handler.record_task_failure,
                entry.provider,
                entry.model_id,
                _say("task_marked_key" if cause == "key" else "task_marked_unreached"),
                server_url=entry.server_url,
            )
            await self.load_selection()
            await self._refresh_status()
        except (
            Exception
        ) as error:  # the failed task is already said; this is a convenience
            _LOG.warning("the failed model could not be marked: %r", error)

    async def _cloud_delegate(self, typed: str) -> None:
        """OMN-27629 C3/C5: send the task with `onex cloud delegate --json`; show the
        answer, one receipt line and the dashboard link, or one plain line."""
        self._write(task_echo_renderable(typed), kind="user")
        sending = await self._goes_along(typed, cloud=True)
        if sending is None:
            return
        task = sending.task
        started = time.monotonic()
        title = task.strip().splitlines()[0] if task.strip() else ""
        automatic = self._cloud_type == self._cloud_types[0]
        self._cloud_result_type = ""
        argv = (
            "cloud",
            "delegate",
            task,
            *(() if automatic else ("--task-type", self._cloud_type)),
            "--json",
            "--output-dir",
            str(cloud_runs_dir()),
        )
        code, out, err = await self._runner.capture(argv, sending.along or None)
        waited = time.monotonic() - started  # AC181: as a local task's card
        document = _last_json_object(out)
        failed = _style("error")
        refused = "" if document else cloud_failure_line(err, self._cloud_where())
        too_long = refused == _say("cloud_too_long")  # it was not sent
        for noted, words in ((LEFT_OUT, "answer_left_out"), (FEWER, "answers_fewer")):
            if noted in err and not too_long:
                self._write(warning_text(_say(words)))
        if not document:
            _LOG.warning("cloud task failed (exit %s): %r", code, err.strip())
            said = refused or _say("cloud_could_not_start")
            if cloud_failure_turns_off(err):  # E15: a refused key; Local again
                self._cloud = False
                with contextlib.suppress(OSError):
                    save_cloud(False)
                self._render_status()
            self._write(Text(f"{tui_design().glyphs.failed} {said}", style=failed))
            if too_long:  # it can be shortened
                self._give_back(typed)
            self.toast(said, "error")
            self._notify_desktop(title, ok=False, started=started)
            return
        # The receipt describes this run. Keep Auto selected for the next prompt.
        if automatic and self._cloud_type == self._cloud_types[0]:
            sent = document.get("task_type")
            resolution = document.get("task_type_resolution")
            if sent in self._cloud_types[1:] and resolution in ("picked", "fallback"):
                self._cloud_result_type = _say(
                    "cloud_type_picked"
                    if resolution == "picked"
                    else "cloud_type_fallback",
                    task_type=sent,
                )
                self._render_status()
        response = document.get("response")
        if document.get("status") != "completed" or not response:
            _LOG.warning("cloud task did not finish: %r", document)
            if cloud_reason_turns_off(document.get("failure_reason")):
                self._cloud = False  # C5: the provider refused the team's key
                with contextlib.suppress(OSError):
                    save_cloud(False)
                self._render_status()
            said = cloud_refusal_line(
                document.get("failure_code"),
                self._cloud_where(),
                document.get("failure_reason"),
            ) or _say(
                "cloud_failed",
                run=_printable(str(document.get("workflow_id") or ""))[:8],
            )
            self._write(Text(f"{tui_design().glyphs.failed} {said}", style=failed))
            self.toast(said, "error")
            self._notify_desktop(title, ok=False, started=started)
            return
        answer = _printable(str(response).strip())
        self._main().query_one("#output", OutputPane).write(
            answer_renderable(answer), kind="answer", plain=answer
        )
        self._was_answered(sending, answer, cloud=True)
        model = _printable(str(document.get("model") or "")) or _say(
            "run_unknown_model"
        )
        badge = badge_for(self._environment[0])
        record: dict[str, object] = {
            "model": model,
            "state": STATE_DONE,
            "task": title,
            "total_tokens": _whole(document.get("total_tokens")),
            "seconds": waited,
            "cost": None,
            "where": _say(
                "went_to_cloud",
                where=_say("mode_cloud_where", badge=badge) if badge else "",
            ),
        }
        run = _printable(str(document.get("workflow_id") or ""))[:8]
        lines = TaskCard.from_recorded(record).lines()
        if run:
            lines.append(Text(_say("run_id", run=run)))
        self._main().query_one("#output", OutputPane).write(
            RunCard(record, None, run),
            kind="facts",
            plain="\n".join(line.plain for line in lines),
        )
        dashboard = document.get("dashboard")
        if isinstance(dashboard, str) and dashboard.startswith("https://"):
            self._write(
                Text(
                    _say("cloud_open_dashboard", url=dashboard),
                    style=f"{_style('accent')} link {dashboard}",
                )
            )
        self.toast(_say("task_done"), "success")
        self._notify_desktop(title, ok=True, started=started)
        self.tasks_done.append(DoneTask(cloud=True))
        self._offer_to_copy(run)

    async def _delegate(self, typed: str) -> None:
        self._write(task_echo_renderable(typed), kind="user")
        sending = await self._goes_along(typed, cloud=False)
        if sending is None:
            return
        task, along = sending.task, sending.along
        started = time.monotonic()
        title = task.strip().splitlines()[0] if task.strip() else ""
        argv = ("delegate", task, "--json")
        live = getattr(self._runner, "capture_live", None)
        if live is not None:  # the same command; its log lines reach the drawer
            code, out, err = await live(
                argv, self._debug_hear, along or None, hear=self._hear_progress
            )
            self._main().query_one("#output", OutputPane).unchecked("")
        else:
            code, out, err = await self._runner.capture(argv, along or None)
        # AC180: latency_ms is the last model call alone; the person waited this.
        waited = time.monotonic() - started
        document = _last_json_object(out)
        self._debug_attempts(document)
        result = document.get("result") if document else None
        if code or not isinstance(result, dict) or not result.get("response"):
            # AC113: one plain sentence, the cause and the fix; the CLI's and the
            # provider's own text go to the log only, and no exit line is drawn.
            raw = (_failure_reason(document) if document else None) or err.strip()
            _LOG.warning("task failed (exit %s): %r", code, raw)
            self.tasks_done.append(DoneTask(_failed_cost(document), failed=True))
            if no_model_set_up(raw):
                # Typed before onex had read the setup, which decides. With a model set
                # up it is a failure like any other: kept, it would be sent again.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._setup_seen.wait(), _status_timeout())
                if not self._status.models:
                    await self._keep_task(typed)
                    return
            asked = _model_asked(document)
            too_long = _too_long(document)
            said = (
                task_too_long(_say, follows=bool(along.earlier))
                if too_long
                else task_failure(
                    _printable(raw),
                    _printable(str(asked or self._status.model or "")),
                    _say,
                )
            )
            self._write(
                Text(f"{tui_design().glyphs.failed} {said}", style=_style("error"))
            )
            if too_long or STAYS in raw:  # no model took it: it can be changed
                self._give_back(typed)
            elif along.earlier:
                self._write(Text(_say("follow_up_failed"), style=_style("muted")))
            self.toast(said, "error")
            self._notify_desktop(title, ok=False, started=started)
            await self._mark_not_working(_printable(raw), asked)
            return
        where = await on_daemon_thread(partial(_where_it_went, document))
        self.toast(_say("task_done"), "success")
        self._notify_desktop(title, ok=True, started=started)
        metrics = result.get("metrics")
        metrics = metrics if isinstance(metrics, dict) else {}
        named = str(result.get("model_name") or "")
        model = "".join(c for c in named if c.isprintable())
        model = model or _say("run_unknown_model")
        cost = _measured_cost(metrics)
        savings = _finite(metrics.get("cost_savings_usd"))
        self.tasks_done.append(DoneTask(cost, savings))
        record: dict[str, object] = {
            "model": model,
            "state": STATE_DONE,
            "task": task.strip().splitlines()[0] if task.strip() else "",
            "tokens_in": _whole(metrics.get("input_tokens")),
            "tokens_out": _whole(metrics.get("output_tokens")),
            "total_tokens": _whole(metrics.get("total_tokens")),
            "seconds": waited,
            "cost": cost,
            "where": where,
        }
        saved: list[tuple[str, str]] = []
        if cost is not None and savings:
            saved.append((_say("run_saved", saved=shown_money(savings)), "saved"))
        elif cost is None:
            saved.append((_say("run_saved_unmeasured"), "detail"))
        run_id = _printable(str(document.get("run_id") or "")) if document else ""
        answer = _printable(str(result["response"]).strip())
        self._main().query_one("#output", OutputPane).write(
            answer_renderable(answer), kind="answer", plain=answer
        )
        self._was_answered(sending, answer, cloud=False, address=result.get("provider"))
        # The card is drawn; copying it gives these plain lines.
        extras = facts_renderable(
            saved, _say("run_id", run=run_id[:8]) if run_id else ""
        )
        lines = TaskCard.from_recorded(record).lines()
        if extras.plain:
            lines.append(extras)
        self._main().query_one("#output", OutputPane).write(
            RunCard(
                record,
                savings if cost is not None else None,
                run_id[:8],
            ),
            kind="facts",
            plain="\n".join(line.plain for line in lines),
        )
        self._offer_to_copy(run_id[:8])

    def _offer_to_copy(self, run: str) -> None:
        """The bottom line after a task: the key that copies its answer, and its run."""
        self._last_run = self._last_run_short = _say("last_copy")
        if run:
            self._last_run += _say("hint_separator") + _say("run_id", run=run)
        self._render_status()


@click.command("tui")
def tui_command() -> None:
    """Open the full-screen onex terminal UI."""
    tui = OnexTui(check_updates=True)
    tui.kept = remembered()
    route_commands()
    restart = tui.run() == RESTART
    if restart and tui.switches_to:  # nothing else is on the terminal for a while
        click.echo(_say("update_switches", version=tui.switches_to))
    if not restart and not tui.return_code:
        for line in goodbye(tui.tasks_done):
            click.echo(line)
    # Only now, with no page open any more, a new onex may take the place of this one
    # (OMN-26620 AC233).
    if said := tui.end_update():
        click.echo(said)
    if restart:
        if said:
            add_note(said)
        # Restart now after /update: the onex that is in place now takes this terminal
        # and opens its TUI, as typing onex would (OMN-25070 AC33).
        program = sys.argv[0]
        if os.sep not in program:
            program = shutil.which(program) or program
        os.execv(program, [program])
