# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The onex TUI without its pages: what it knows and does, for the pages to use. The whole
one, ``OnexTui``, is in ``cli_tui``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import shlex
import signal
import time
from abc import abstractmethod
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Protocol, cast
from weakref import WeakKeyDictionary

import click
from pydantic import SecretStr
from rich.cells import cell_len
from rich.text import Text
from textual import events
from textual.app import SuspendNotSupported
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.dom import DOMNode
from textual.driver import Driver
from textual.notifications import Notification, SeverityLevel
from textual.screen import Screen
from textual.theme import Theme
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Input, OptionList, Static
from textual.worker import Worker

from omnimarket.enums.enum_dashboard_start_fault import is_dashboard_sentence
from omnimarket.handlers.adapter_terminal_environment import terminal_environment
from omnimarket.handlers.cli_failure import log_detail
from omnimarket.handlers.run_progress import RunProgress
from omnimarket.handlers.task_context import TaskContext, fitting, server_in
from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.models.model_local_server_details import ModelLocalServerDetails
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    CLOUD_SIGN_IN_FIRST,
    cloud_blocker,
    cloud_saved,
    run_environment,
    save_cloud,
    task_types,
)
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import (
    NotificationStore,
    RemovalUndo,
    ToastApp,
    ToastStack,
    terminal_notification,
)
from omnimarket.nodes.node_onex_setup_effect.cli_history import (
    HistoryUnreadableError,
    earlier_tasks,
)
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import cut_middle
from omnimarket.nodes.node_onex_setup_effect.cli_selection import TINT, selection_css
from omnimarket.nodes.node_onex_setup_effect.cli_selection import tint as selection_tint
from omnimarket.nodes.node_onex_setup_effect.cli_shell import (
    PageHead,
    SectionState,
    TabBar,
)
from omnimarket.nodes.node_onex_setup_effect.cli_shell import say as shell_say
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import PROGRAM
from omnimarket.nodes.node_onex_setup_effect.cli_theme import (
    ONEX_VARIABLES,
    built_in_tokens,
    colours_for,
    legible,
    measurable,
    restore_truecolour,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.cli_welcome_cards import (
    HomePlan,
    home_parts,
    home_plan,
    next_step,
)
from omnimarket.nodes.node_onex_setup_effect.cli_welcome_motion import WelcomeMotion
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    on_daemon_thread,
    stop_and_reap_running,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_account_watch import (
    header_name,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_cloud_end import (
    HandlerSetupCloudEnd,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_save_models import (
    HandlerSetupSaveModels,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_settings_page import (
    HandlerSetupSettingsPage,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.project_files import (
    file_to_explain,
    files_of,
    files_offered,
    names_here,
    typed_name,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.system_programs import copy_text
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_status import (
    ModelTuiStatus,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import ModelTuiUsage
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _CATALOG,
    _DOCKER_ACTIVE,
    _HELD_DOWN,
    _HOLD_SECONDS,
    _LOG,
    _NAME_CELLS,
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
    _find_attempts,
    _hosted,
    _last_json_object,
    _last_line,
    _lazy,
    _notify_after_seconds,
    _now,
    _printable,
    _quits,
    _recheck_local,
    _runnable,
    _safe_server,
    _say,
    _shortcut_paths,
    _spinner_frames,
    _theme_ansi,
    command_tree,
    sign_in_ended,
    sign_in_required,
    signed_in_account,
    signed_in_name,
)
from omnimarket.nodes.node_onex_setup_effect.tui_follow_up import Sending, Talk, asked
from omnimarket.nodes.node_onex_setup_effect.tui_offer import OfferingInput
from omnimarket.nodes.node_onex_setup_effect.tui_output import (
    DoneTask,
    OutputPane,
    _CommandMenu,
    activity_renderable,
    flow_renderable,
    welcome_renderable,
)
from omnimarket.nodes.node_onex_setup_effect.tui_paste import PastedTexts
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    badge_for,
)

if TYPE_CHECKING:
    from omnimarket.handlers.model_removal_undo import ModelRemovalSnapshot
    from omnimarket.handlers.update_record import Choice
    from omnimarket.models.cloud_provider_sync.model_cloud_part import ModelCloudPart
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_add_models import (
        ModelSetupCloudKey,
    )
    from omnimarket.nodes.node_onex_setup_effect.protocols.protocol_setup_own_computer import (
        ProtocolSetupOwnComputer,
    )
    from omnimarket.nodes.node_onex_setup_effect.tui_restart import ModelKeptSession


#: What a person puts in: a paste waits its turn as a key does (AC207).
_Typed = events.Key | events.Paste


def _key_of(event: _Typed) -> str:
    """The name of a key, and none for a paste."""
    return event.key if isinstance(event, events.Key) else ""


def _writes(event: _Typed) -> bool:
    """Whether ``event`` is text for a line. "?" on an empty one opens the keys."""
    if isinstance(event, events.Paste):
        return True
    return event.is_printable and event.key != "question_mark"


class ProtocolSignIn(Protocol):
    """The sign-in screen, as the app that runs it knows it."""

    async def sign_in(self, runner: ProtocolTuiRunner, argv: tuple[str, ...]) -> None:
        """Run ``argv`` and show what it says."""


class OnexApp(ToastApp):
    """What the onex TUI knows and does. Its pages know it by this class; ``OnexTui`` adds
    what opens them."""

    settings_page: HandlerSetupSettingsPage
    save_models: HandlerSetupSaveModels
    cloud_end: HandlerSetupCloudEnd
    own_computer: ProtocolSetupOwnComputer

    def watch_theme(self, name: str) -> None:
        """A theme change brings that theme's own choice of background."""
        self.ansi_color = _theme_ansi(name, self.get_theme(name))

    TITLE = _say("notify_title")
    CSS = """
    Screen { layout: vertical; }
    /* Bottom right, above the hint line or the prompt box (ToastStack.mark seats
       it): a toast never hides the header or a panel's first line (W4). */
    ToastRack { dock: bottom; align: right bottom; margin: 0 0 1 0; }
    /* A tab covers the main screen: the welcome behind must not show at its edges
       (Textual leaves a modal screen transparent in ANSI colour). */
    _TabbedScreen { background: $background; }
    _TabbedScreen:ansi { background: ansi_default; }
    /* Too small for a tab: its parts give way to one sentence. */
    #too-small { display: none; width: 100%; height: auto; padding: 1 2; text-align: center; }
    _TabbedScreen.-small > * { display: none; }
    _TabbedScreen.-small > #too-small { display: block; }
    Screen { layers: default who job; }
    #who { layer: who; dock: right; width: auto; height: 1; padding: 0 1; background: $background; }
    #header { height: 2; padding: 0 1; margin-top: 1; }
    #welcome { display: none; height: auto; margin-top: 1; }
    #bigmark { width: 100%; height: auto; text-align: center; }
    /* The rule lines, cards and flow are drawn centred, each block lined up
       (operator design 2026-12-06). */
    #diagram { width: 100%; height: auto; }
    #guide-wrap { display: none; height: auto; margin-top: 1; }
    #guide-title { width: 100%; }
    #guide { width: 100%; height: auto; }
    #guide-compact { display: none; height: auto; margin-top: 1; }
    #next-step { display: none; width: 100%; height: 1; margin-top: 1; text-align: center; }
    #diagram-title { width: 100%; margin-top: 1; }
    Screen.-roomy #promptrow { height: 3; border: round $primary; }
    #summary { height: 2; padding: 0 1; margin-top: 1; }
    #conversation { height: 1fr; }
    #output { height: auto; max-height: 100%; padding: 0 1; scrollbar-size-vertical: 1; scrollbar-color: $border; scrollbar-background: $background; }
    OutputBlock { height: auto; padding-left: 1; }
    OutputBlock.-cursor { border-left: heavy $accent; padding-left: 0; background: $boost; }
    OutputBlock.-user { background: $chip; padding: 0 1; margin-top: 1; }
    OutputBlock.-answer { border: round $primary; padding: 0 1; margin-top: 1; }
    OutputBlock.-facts { margin-bottom: 1; }
    Screen.-roomy OutputBlock.-facts { border: round $success; padding: 0 1; margin: 1 0; }
    OutputBlock.-answer.-cursor, Screen.-roomy OutputBlock.-facts.-cursor { border: heavy $accent; padding: 0 1; }
    /* The / list (AC26) sits open under the prompt, with no title and no box;
       the line under it counts the rest. No scrollbar: the count says there is
       more. Its rows start where the prompt's text does. */
    #palette { height: auto; border: none; padding: 0; background: $background; overflow-y: hidden; display: none; }
    #palette > .option-list--option { padding: 0; color: $muted; }
    #palette-more { display: none; height: 1; padding: 0; background: $background; color: $muted; }
    Screen.-roomy #palette, Screen.-roomy #palette-more { padding: 0 0 0 1; }
    #promptrow { height: 1; margin-top: 1; }
    /* An update whose window is closed (AC232): one line in the blank row above the
       prompt, so nothing on the page moves when it comes or goes. */
    #updating { height: 1; padding: 0 1; display: none; }
    Screen.-updating #updating { display: block; }
    Screen.-updating #promptrow { margin-top: 0; }
    #promptmark { width: 2; color: $primary; text-style: bold; }
    #prompt { width: 1fr; border: none; height: 1; padding: 0; background: $background; }
    #status { height: 1; padding: 0 1; background: $panel; color: $text-muted; }
    #activity { height: 1; padding: 0 2; margin-top: 1; display: none; }
    #drawer { height: auto; max-height: 14; padding: 0 1; border: round $accent; display: none; }
    /* A page beside the sidebar has no frame of its own and takes the space
       the sidebar leaves (AC22, AC30). */
    .-shelled #form, .-shelled #deleg, .-shelled #board, .-shelled #pick, .-shelled #dockerbox, .-shelled #mboard, .-shelled #tboard, .-shelled #sboard { width: 100%; max-width: 100%; height: 1fr; border: none; padding: 0 0 0 1; background: $background; }
    /* Below 30 rows no blank row above or below the title: the page starts
       on the row under it (A23 item 40). */
    .-short > PageHead { height: 4; padding: 3 1 0 1; }
    .-short.-shelled #form, .-short.-shelled #deleg, .-short.-shelled #board, .-short.-shelled #pick, .-short.-shelled #dockerbox, .-short.-shelled #tboard, .-short.-shelled #sboard { padding: 0 0 1 1; }
    .-short.-shelled #rpage { padding: 0 1 1 1; }
    """ + selection_css()
    #: ctrl+p is onex's own / menu, not Textual's palette (Amendment 23, item 34).
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("ctrl+c", "interrupt", "Cancel or quit", priority=True),
        Binding("ctrl+p", "slash_menu", show=False, priority=True),
        Binding("ctrl+y", "copy_answer", "Copy the answer", show=False, priority=True),
        Binding("f2", "toggle_debug", "Debug drawer", show=False, priority=True),
        Binding("alt+up", "block_up", "Previous block", show=False, priority=True),
        Binding("alt+down", "block_down", "Next block", show=False, priority=True),
        Binding("escape", "escape", "Close or cancel", show=False),
        Binding("tab", "complete", "Complete", show=False, priority=True),
        # OMN-27629 C1/C2: Local or Cloud on the prompt, and the cloud task type.
        Binding("shift+tab", "toggle_cloud", show=False, priority=True),
        Binding("ctrl+t", "cloud_task_type", show=False, priority=True),
        Binding("down", "palette_down", show=False),
        Binding("up", "palette_up", show=False),
    ]

    def __init__(
        self,
        *,
        root: click.Group,
        runner: ProtocolTuiRunner,
        own_runner: bool,
        load_status: Callable[[], Awaitable[ModelTuiStatus]],
        list_models: ListModels | None,
        load_index: LoadIndex,
        read_server: ReadServer,
        stored_key: StoredKey | None,
        load_usage: Callable[[], Awaitable[ModelTuiUsage]],
        check_updates: bool,
    ) -> None:
        restore_truecolour(terminal_environment())  # before the console reads it
        # Each theme keeps the terminal's colours or paints its own (operator
        # 2026-12-05: onex-dark paints black; onex-light and the ANSI themes
        # keep the terminal's). The starting theme's choice, then watch_theme.
        super().__init__(
            ansi_color=_theme_ansi(ThemeStore.load() or tui_design().theme.name)
        )
        self._load_usage = load_usage
        #: Whether the start reads the index once a day for a newer onex
        #: (OMN-25070 AC33); only the real onex TUI asks for it.
        self._check_updates = check_updates
        #: Asks failed local models again when Models opens (OMN-26620 AC97).
        self.recheck_local = _recheck_local
        #: The order of the models and their tests, as last read.
        self.usage = ModelTuiUsage()
        self._stored_key: StoredKey | None = stored_key
        self._load_index: LoadIndex = load_index
        self._read_server: ReadServer = read_server
        design = tui_design()
        themes_to_register = [design.theme, *design.themes.values()]
        for listed in themes_to_register:
            tokens = legible(listed)  # 2026-12-05: every theme reads
            paint = tokens.paint()  # none of its own where the terminal's shows
            self.register_theme(
                Theme(
                    name=tokens.name,
                    dark=tokens.dark,
                    primary=tokens.primary,
                    secondary=tokens.secondary,
                    accent=tokens.accent,
                    success=tokens.success,
                    warning=tokens.warning,
                    error=tokens.error,
                    foreground=tokens.foreground,
                    background=paint.background,
                    surface=paint.surface,
                    panel=paint.panel,
                    boost=tokens.boost,
                    variables={
                        "border": tokens.border,
                        "chip": tokens.chip,
                        "muted": tokens.muted,
                        "toggle-on": tokens.toggle_on,
                        "toggle-off": tokens.toggle_off,
                        "route-cheap": tokens.route_cheap,
                        "route-fallback": tokens.route_fallback,
                    },
                )
            )
        # Textual's own themes, their colours made legible and onex's own made
        # from their palettes (operator 2026-12-05: "check all theme and make
        # it better"). An ANSI theme keeps the terminal's palette.
        ours = {tokens.name for tokens in themes_to_register}
        for name, built_in in list(self.available_themes.items()):
            if name in ours or not measurable(built_in):
                continue
            tokens = built_in_tokens(built_in)
            self.register_theme(
                dataclasses.replace(
                    built_in,
                    primary=tokens.primary,
                    secondary=tokens.secondary,
                    accent=tokens.accent,
                    success=tokens.success,
                    warning=tokens.warning,
                    error=tokens.error,
                    foreground=tokens.foreground,
                    variables={
                        **built_in.variables,
                        **{
                            variable: getattr(tokens, token)
                            for variable, token in ONEX_VARIABLES.items()
                        },
                    },
                )
            )
        saved_theme = ThemeStore.load()
        if saved_theme is not None and saved_theme not in self.available_themes:
            _LOG.warning(
                "the kept theme %r is not available; using the default", saved_theme
            )
            saved_theme = None
        self.theme = saved_theme or design.theme.name
        self.ansi_color = _theme_ansi(self.theme, self.get_theme(self.theme))
        # OMN-26688: only what the prompt can run is loaded (the customer
        # commands, less those a tab replaces); loading every onex command
        # held the first frame back by seconds.
        self._commands = command_tree(root, keep=_runnable)
        self._cli_root = root
        self._runner: ProtocolTuiRunner = runner
        #: The app made its own runner, the real CLI, which is slow to start.
        self._own_runner = own_runner
        self._list_models = list_models
        self._load_status = load_status
        self._status = StatusStore.load()
        design = tui_design()
        self._toasts = ToastStack(
            self,
            most=design.feedback.max_toasts,
            seconds={
                "success": design.feedback.success_seconds,
                "info": design.feedback.info_seconds,
                "warning": design.feedback.warning_seconds,
            },
            glyphs={
                "success": design.glyphs.done,
                "info": design.glyphs.info,
                "warning": design.glyphs.warning,
                "error": design.glyphs.error,
            },
            strip=(design.glyphs.done, design.glyphs.failed),
        )
        #: Settings' switch for desktop notifications (AC28).
        self.desktop_notifications = NotificationStore.load()
        #: What reads and restores a removal; the real CLI's own stores only.
        self.removal_undo = RemovalUndo() if own_runner else None
        #: The last removal: what was read, until when, what, delegation then, and how
        #: its cloud part ended.
        self._undo: (
            tuple[ModelRemovalSnapshot, float, str, bool, ModelCloudPart] | None
        ) = None
        #: The bottom line's words after a task: the key that copies its answer, and its
        #: run (OMN-26620 AC219). The task's own line has the model and the cost.
        self._last_run = ""
        #: OMN-27629 C1/C2: whether a typed task goes to the cloud, and its type.
        #: S1: from the saved choice, while it can run here.
        self._cloud = cloud_saved() and cloud_blocker() is None
        self._cloud_types = task_types()
        self._cloud_type = self._cloud_types[0]
        self._cloud_result_type = ""
        #: C6: the environment this onex uses, read once; DEV or STAGING off prod.
        self._environment = run_environment()
        #: The same without the run, for a narrow window.
        self._last_run_short = ""
        self._started = False
        #: The welcome's animation and Settings' Motion switch (E5).
        self.welcome_motion = WelcomeMotion(self, redraw=self._render_guide)
        #: Failures in a row of `onex login` and `onex logout`.
        self._sign_failures: Counter[str] = Counter()
        #: What the next sign-in screen says in place of "please sign in".
        self.gate_notice = ""
        self._active_task: Worker[None] | None = None
        #: Whether it has taken its first step.
        self._task_begun = False
        self._task_verb = ""
        self._task_started = 0.0
        #: The debug drawer's lines and the step the running command is in.
        self._debug_lines: list[str] = []
        self._step = ""
        self._step_started = 0.0
        #: Where the running task is, as it tells it itself (AC197).
        self._progress: RunProgress | None = None
        self._ticker: Timer | None = None
        #: The tab a Tab press is switching to, until it is on screen.
        self.tab_pending: str | None = None
        #: The key sent to a page last, and the part of it, until it has done its work.
        self._at_work: _Typed | None = None
        self._at_part: Widget | None = None
        # The keys and pastes typed meanwhile, held until what it did is on screen,
        # then replayed one at a time (K1, K2, K7, AC207).
        self._held_keys: list[_Typed] | None = None
        self._replays: list[_Typed] = []
        self._hold_timer: Timer | None = None
        self._hold_until = 0.0
        #: When the first Ctrl+C that waits goes ahead of the others.
        self._stop_by = 0.0
        #: The page each key was sent to, until it is back from there (K5).
        self._sent_to: WeakKeyDictionary[_Typed, Screen[object]] = WeakKeyDictionary()
        self._spinner: Timer | None = None
        self._history: list[str] = []
        #: The project's files while an ``@`` offers them, else None; and those
        #: taken from its menu, whose names may hold spaces (AC202).
        self._offered_files: tuple[str, ...] | None = None
        self._offered_in = ("", 0)  # what was typed then, and where the cursor was
        self._taken_files: set[str] = set()
        #: What was pasted into the tasks (AC207).
        self.pasted = PastedTexts()
        #: What a follow-up goes on from; /clear begins a new one (AC201).
        self._talk = Talk()
        self._cloud_person: str | None = None  # whose tasks the cloud's are
        self._recall = 0
        #: What was typed, and what the prompt held after the last arrow key.
        self._typed = self._recalled = ""
        #: The arrow keys pressed until the tasks of earlier days are read, which the first
        #: up key asks for; None from then on (AC227).
        self._recall_steps: list[int] | None = []
        self._opened = datetime.now(UTC)
        #: What this onex did, for the lines after it was quit (AC221).
        self.tasks_done: list[DoneTask] = []
        #: Whether the last /config save set up every choice.
        self.setup_ok = False
        self.setup_passed = False
        #: The provider the CLI refused to remove as the last one tasks can
        #: use; x on it again asks the last-provider question (amendment 15).
        self.last_refused: str | None = None
        #: OMN-26620 AC118: the CLI's sentence when the settings file could not be
        #: read (damaged), as the last setup read said it; ``None`` when it was read.
        self.settings_damaged: str | None = None
        #: The setup as last read, so a tab opens at once and refreshes after.
        self._selection_read: ModelTuiSelection | None = None
        #: The setup read started with the app, so the first tab need not wait
        #: for one (measured 2026-11-13: 5.1 s before the first /model showed).
        self._warming: asyncio.Task[ModelTuiSelection] | None = None
        #: When the setup was last read, and whether any tab has opened yet: only
        #: the start-up read can be one no tab has shown.
        self._read_at = 0.0
        self._shown = False
        #: The dashboard state read started with the app (the real CLI takes
        #: about 2.8 s to answer, measured 2026-11-25), and the last one read.
        self._dashboard_warm: asyncio.Task[dict[str, object]] | None = None
        self._dashboard_last: dict[str, object] | None = None
        #: The stack's services as last read, for the sidebar.
        self.docker_log = ""
        #: The last start in onex's own words, shown when docker's say nothing plain.
        self.docker_note = ""
        #: Start's note was dropped because every service then read ready.
        self.docker_start_settled = False
        self.docker_start_reason = ""
        self.docker_problem: str | None = None
        self.docker_since: datetime | None = None
        self._stack_last: tuple[tuple[str, str], ...] | None = None
        self._sections_reading = False
        #: Whether a status read has landed this session. The OMN-26620 AC7
        #: seed shows in the status bar at once, but the /delegation tab still
        #: waits for a read: a state nobody has read is never drawn as OFF
        #: (review 2026-11-15), and an untouched Save never sends off over it.
        self._status_read = False
        #: Set by that first read, for a task that waits for it.
        self._setup_seen = asyncio.Event()
        #: How many status reads have started: only the newest one is shown.
        self._status_reads = 0
        #: An older delegation setup is repaired once for each opening.
        self._repair_started = False
        #: The first launch's tip is still to be written (A23 item 21).
        #: What each server said, by (URL, models), with when it was asked.
        self._said: dict[
            tuple[str, tuple[str, ...]],
            tuple[float, dict[str, ModelLocalServerDetails]],
        ] = {}

    def get_driver_class(self) -> type[Driver]:
        """Textual's own driver, on a terminal whose window may close (AC186)."""
        chosen = super().get_driver_class()
        if chosen.__name__ != "LinuxDriver":  # Windows, or named by the environment
            return chosen
        from omnimarket.nodes.node_onex_setup_effect.tui_terminal import TerminalDriver

        return TerminalDriver

    async def on_unmount(self) -> None:
        """A quit, even during start-up, ends the start-up reads and every onex
        run still in flight, and waits (bounded) until each is reaped, so none
        outlives the app (OMN-26620 AC39). The runs are waited for, not the
        tasks: a gather ends at its first cancelled read, before the others. A connection
        to the cloud ends with onex (OMN-28703)."""
        await self.own_computer.close()
        await stop_and_reap_running(
            read for read in (self._warming, self._dashboard_warm) if read is not None
        )

    def read_usage_again(self) -> None:
        """Read the measured numbers; the pages that show them draw them."""
        _: Worker[None] = self.run_worker(
            self._read_usage, exclusive=True, group="usage"
        )

    async def _read_usage(self) -> None:
        try:
            self.usage = await self._load_usage()
        except Exception as error:  # the pages keep what was read before
            log_detail("onex usage", repr(error))
        for screen in self.screen_stack:
            read = getattr(screen, "usage_read", None)
            if callable(read):
                read()
        self.refresh_shell()

    @property
    def _selection(self) -> ModelTuiSelection | None:
        """The selected models, as last read."""
        return self._selection_read

    @_selection.setter
    def _selection(self, selection: ModelTuiSelection | None) -> None:
        # Every title row says how many providers and models: a read that
        # lands after a page is drawn draws them again (review 2026-12-05).
        self._selection_read = selection
        if self.is_running:
            self.refresh_shell()

    def summary_parts(self) -> tuple[str, list[tuple[str, str]]]:
        """The setup in a few words for every page's title row (2026-12-05):
        providers, the models' state and delegation, as last read; a part not
        read yet is left out. The dot is the worst state shown."""
        parts: list[tuple[str, str]] = []
        states = self.section_states()
        # A model problem is said before the providers' count, so it does not
        # read as if the providers failed (R1-18, 2026-12-06).
        trouble = states.get("model", SectionState()).tone in ("error", "warning")
        for name in ("model", "config") if trouble else ("config", "model"):
            if name in states:
                state = states[name]
                parts.append((state.word, state.tone or "muted"))
        if self._status_read and self._status.delegation not in (None, "unknown"):
            on = self._status.delegation == "hook"
            parts.append(
                (
                    shell_say("strip_delegation_on" if on else "strip_delegation_off"),
                    "success" if on else "muted",
                )
            )
        roles = {role for _, role in parts}
        tone = next((r for r in ("error", "warning") if r in roles), "success")
        return tone, parts

    def _repair_old_delegation(self, repair: str | None) -> None:
        """Run the switch's own "on" when the status found an older setup."""
        if repair is None or self._repair_started:
            return
        self._repair_started = True
        paused = ("--no-prompts",) if repair == "paused" else ()
        commands = tuple((*argv, *paused) for argv in tui_design().delegation.enable)
        self.run_worker(
            self.apply_delegation(ModelTuiDelegationChoice(on=True, commands=commands)),
            group="delegation-repair",
        )

    #: The last task typed while no model was set up, in memory only (AC191).
    kept_task: str | None = None

    def _render_next_step(self) -> None:
        """The next-step line under the welcome (screen review R1-10, R1-11):
        what to do next for the setup as read, centred; gone once a task was
        sent, while the / menu is open, and where the guide has no room."""
        main = self._main()
        for line in main.query("#next-step").results(Static):
            text = next_step(self._status)
            palette = main.query("#palette")
            palette_open = bool(palette) and palette.first(OptionList).display
            line.update(text)
            line.styles.margin = (0 if self._home_plan().tight else 1, 0, 0, 0)
            line.display = (
                bool(text.plain)
                and not self._started
                and not palette_open
                and self._home_plan().guide is not None
            )
        if example := self._offered_example():
            main.query_one("#prompt", OfferingInput).offer(
                tui_design().prompt_examples, example
            )

    #: A task for the project onex was started in, once its files are known (AC217).
    _example = ""

    async def _find_example(self) -> None:
        """Look for a file to explain; in a large project that takes a while."""
        files = tui_design().files
        names = await on_daemon_thread(partial(names_here, files.most))
        name = await on_daemon_thread(partial(file_to_explain, names))
        if name:
            self._taken_files.add(name)
        self._example = (
            files.example.format(file=name) if name else files.example_without_file
        )
        if self.is_running:
            self._render_next_step()

    def _offered_example(self) -> str:
        """The task the empty prompt offers: until the first one, with a model for it."""
        status = self._status
        no_model = not status.models or status.runnable_models == 0
        return "" if self._started or no_model else self._example

    def section_states(self) -> dict[str, SectionState]:
        """Each sidebar section's state word, from what was last read."""
        states: dict[str, SectionState] = {}
        entries = self._selection.entries if self._selection else ()
        if entries:
            providers = len({e.provider for e in entries})
            states["config"] = SectionState(shell_say("nav_providers", count=providers))
            failed = sum(e.status == "failed" for e in entries)
            untested = sum(e.status == "untested" for e in entries)
            if failed:
                model = SectionState(
                    shell_say("nav_not_working", count=failed), "error"
                )
            elif untested:
                model = SectionState(
                    shell_say("nav_not_tested", count=untested), "warning"
                )
            else:
                model = SectionState(shell_say("nav_models", count=len(entries)))
            states["model"] = model
        if self._status_read and self._status.delegation != "unknown":
            on = self._status.delegation == "hook"
            states["delegation"] = SectionState(
                shell_say("nav_on" if on else "nav_off")
            )
        dashboard = self._dashboard_last
        if dashboard is not None:
            evidence = dashboard.get("evidence")
            url = evidence.get("url") if isinstance(evidence, Mapping) else None
            running = dashboard.get("status") == "success" and bool(url)
            states["dashboard"] = SectionState(
                shell_say("nav_running" if running else "nav_stopped")
            )
        if self._stack_last is not None:
            up = any(state in _DOCKER_ACTIVE for _, state in self._stack_last)
            states["docker"] = SectionState(shell_say("nav_on" if up else "nav_off"))
        states["settings"] = SectionState(str(self.theme).removeprefix("onex-"))
        return states

    #: The signed-in name read last.
    _named: str = ""

    def person(self) -> str:
        """The signed-in name, "" when it cannot be read.

        The saved name is of the environment chosen now: after a switch in another
        window, the name stays with the badge until both change (OMN-27629 AC13)."""
        if run_environment()[0] == self._environment[0]:
            self._named = signed_in_name() or ""
        return self._named

    def account_words(self) -> tuple[str, str]:
        """Who is signed in, for the right of the tab row, and its colour;
        "" before the first read."""
        if not self._status_read:
            return "", "muted"
        if self._status.signed_in is False:
            return shell_say("page_head_signed_out"), "muted"
        name = self.person() or shell_say("page_head_signed_in")
        return shell_say("page_head_account", who=name), "success"

    def refresh_shell(self) -> None:
        """Draw every open tab row and page title again."""
        for screen in self.screen_stack:
            for tabs in screen.query(TabBar):
                tabs.show()
            for head in screen.query(PageHead):
                head.show()

    def read_sections(self) -> None:
        """Read the dashboard and stack states the sidebar has not seen yet."""

        async def go() -> None:
            try:
                if self._selection is None:
                    await self.load_selection()
                if self._dashboard_last is None:
                    await self.dashboard_state()
                if self._stack_last is None:
                    await self.docker_state()
            except Exception as error:  # a word stays blank; the page says why
                _LOG.warning("sidebar read failed: %r", error)
            self.refresh_shell()

        self.refresh_shell()
        if not self._sections_reading:
            self._sections_reading = True
            self.run_worker(go(), group="sections")

    async def on_event(self, event: events.Event) -> None:
        if not isinstance(event, _Typed):
            await super().on_event(event)
            return
        if event.is_forwarded:
            await self._key_back(event)
            return
        replay = event in self._replays
        if replay:
            self._replays.remove(event)
        elif self._held_keys is not None or not self._may_go(event):
            self._hold(event)
            return
        if (
            _key_of(event) == "escape"
            and self._toasts.dismiss_errors()
            and not self._esc_cancels()
        ):
            pass  # an error stays until Esc, and that Esc closes no page or menu
        elif self._page_drawn():
            await self._send_key(event)
        else:
            self._hold(event, first=replay)
            return
        self._release_next()

    async def _send_key(self, event: _Typed) -> None:
        """Hand ``event`` to the page on top. It is at work until it is back."""
        main = self._main()
        if self.screen is main and main.focused is None:
            # A tab just closed: the main screen gets its focus back a
            # moment later, and a key typed meanwhile would be lost.
            with contextlib.suppress(NoMatches):
                main.set_focus(main.query_one("#prompt", Input))
        self._sent_to[event] = self.screen
        self._at_work, self._at_part = event, self.focused or self.screen
        await super().on_event(event)
        # One that acts at once is followed too: Enter on the first screen sends what it
        # chose, and the next key was lost on that screen (F1).
        self._go_behind(event, self._at_part, again=True)

    def _may_go(self, event: _Typed) -> bool:
        """Whether what the keys before ``event`` did is on screen, so that it can be
        sent on: any key acts on what was there when it was typed (K1, K2, K7)."""
        key = _key_of(event)
        if self._page_read():
            # A page is on its way, and the key is for that one. One more Tab goes on
            # from there, and Ctrl+C needs no page.
            onward = self.tab_pending is not None and key in ("tab", "shift+tab")
            return onward or key == "ctrl+c"
        last, part = self._at_work, self.focused or self.screen
        if last is None:
            return True
        if part is not self._at_part:
            return False
        if _writes(last) and _writes(event) and isinstance(part, Input):
            return True  # one more letter of the same line
        return key == _key_of(last) and key in _HELD_DOWN

    def _go_behind(self, key: _Typed, part: DOMNode | None, *, again: bool) -> None:
        """Follow ``key`` from the part it was sent to, part by part, up to the app, and
        ``again`` behind what it sent from there, such as the line that Enter submits.
        Whoever comes after both finds their work done (K7)."""
        if part is None or part is self:
            self.call_later(self._came_behind, key, again=again)
        elif not part.call_later(self._go_behind, key, part.parent, again=again):
            self.call_later(self._came_behind, key, again=again)  # the page has gone

    def _came_behind(self, key: _Typed, *, again: bool) -> None:
        if key is not self._at_work:
            return
        if again:
            self._go_behind(key, self._at_part, again=False)
            return
        self._at_work = None
        self._release_next()

    async def _key_back(self, event: _Typed) -> None:
        """A key its page had no use for: onex looks for it among the keys of the page
        on top. When that is another one by now, the key was not typed for it (K5)."""
        page = self._sent_to.pop(event, None)
        if page is None or page in self.screen_stack[-1:]:
            await super().on_event(event)

    def _page_read(self) -> bool:
        """Whether the next page is being read."""
        return any(worker.group == "tabs" for worker in self.workers)

    def _page_drawn(self) -> bool:
        """Whether the page on top has its parts. A key that came before that
        ended onex: Tab writes to a line that is not there yet (OMN-26620 K3)."""
        return all(page.is_mounted for page in self.screen_stack[-1:])

    def _hold(self, event: _Typed, *, first: bool = False) -> None:
        """Keep ``event`` until it may go, behind those typed before it (K3)."""
        if self._held_keys is None:
            self._held_keys = []
            self._hold_until = time.monotonic() + _HOLD_SECONDS
        if _key_of(event) == "ctrl+c" and not any(
            _key_of(k) == "ctrl+c" for k in self._held_keys
        ):
            self._stop_by = time.monotonic() + _HOLD_SECONDS
        self._held_keys.insert(0 if first else len(self._held_keys), event)
        if self._hold_timer is None:
            self._hold_timer = self.set_timer(0.01, self._release_next)

    def _release_next(self) -> None:
        """Replay the first held key to whatever is on screen now, once it may go or
        after _HOLD_SECONDS. The next one waits for what this one does."""
        if self._hold_timer is not None:
            self._hold_timer.stop()
            self._hold_timer = None
        if self._held_keys is None or self._replays:
            return  # none waits, or the one sent back is not here yet
        if not self._held_keys:
            self._held_keys = None
            return
        now = time.monotonic()
        stop = next(
            (n for n, k in enumerate(self._held_keys) if _key_of(k) == "ctrl+c"), None
        )
        if stop is not None and (self._page_read() or now >= self._stop_by):
            # Ctrl+C is for onex, so no page keeps it, and it waits one second in all.
            # What was typed before it is dropped, as in a terminal: it never answers
            # the question that Ctrl+C asks (F2).
            del self._held_keys[:stop]
        elif now < self._hold_until and not self._may_go(self._held_keys[0]):
            self._hold_timer = self.set_timer(0.01, self._release_next)
            return
        self._hold_until = now + _HOLD_SECONDS
        held = self._held_keys.pop(0)
        if _key_of(held) == "ctrl+c":
            self._stop_by = self._hold_until  # the next Ctrl+C waits for this one
        again = (
            events.Key(held.key, held.character)
            if isinstance(held, events.Key)
            else events.Paste(held.text)
        )
        self._replays.append(again)
        self.post_message(again)

    def _main(self) -> Screen[object]:
        """The main screen: its log and status bar, even while a tab is open."""
        return cast(Screen[object], self.screen_stack[0])

    def toast(
        self,
        words: str,
        kind: str,
        *,
        title: str = "",
        seconds: float | None = None,
    ) -> None:
        """One toast at the top right, of ``kind`` success, info, warning or
        error (AC27)."""
        severity: SeverityLevel = "information"
        if kind == "warning" or kind == "error":
            severity = "warning" if kind == "warning" else "error"
        self.notify(
            words,
            title=title,
            severity=severity,
            timeout=seconds,
            markup=False,
            kind=kind,
        )

    def notify(
        self,
        message: str,
        *,
        title: str = "",
        severity: SeverityLevel = "information",
        timeout: float | None = None,
        markup: bool = True,
        kind: str = "",
    ) -> None:
        """Every pop-up, Textual's own too, keeps AC27's times and its limit.
        ``timeout`` counts only with ``kind``: otherwise the severity sets it."""
        seconds = timeout if kind else None
        kind = kind or {"information": "info"}.get(severity, severity)
        self._toasts.add(message, kind, title=title, seconds=seconds, markup=markup)

    def _refresh_notifications(self) -> None:
        super()._refresh_notifications()
        self.call_after_refresh(self._toasts.mark)

    def _unnotify(self, notification: Notification, refresh: bool = True) -> None:
        super()._unnotify(notification, refresh)
        self.call_later(self._toasts.release)

    def clear_notifications(self) -> None:
        self._toasts.forget()
        super().clear_notifications()

    def _toast(self, line: Text | str, *, ok: bool, fix: str = "") -> None:
        """How an action ended, over whatever is open; a failure says its fix."""
        words = line.plain if isinstance(line, Text) else line
        if fix and not ok:
            words = f"{words}\n{_say(fix)}"
        self.toast(
            words,
            "success" if ok else "error",
            title=_say("toast_done" if ok else "toast_failed"),
        )

    def _warn(self, line: Text) -> Text:
        """A problem the page says in amber, said in a toast too."""
        self.toast(line.plain, "warning")
        return line

    def _notify_desktop(self, what: str, *, ok: bool, started: float) -> None:
        """Tell a window nobody is looking at that a long job ended (AC28)."""
        driver = self._driver
        if (
            driver is None
            or self.app_focus
            or not self.desktop_notifications
            or time.monotonic() - started < _notify_after_seconds()
        ):
            return
        body = _say("notify_done" if ok else "notify_failed", what=what)
        for sequence in terminal_notification(
            _say("notify_title"), body, failed=not ok
        ):
            driver.write(sequence)
        driver.flush()

    def can_undo(self) -> bool:
        return self._undo is not None and _now() < self._undo[1]

    async def _before_removal(
        self, provider: str, entries: Sequence[ModelCatalogEntry]
    ) -> ModelRemovalSnapshot | None:
        """Read what a removal can change; None when it cannot be undone."""
        undo = self.removal_undo
        if undo is None:
            return None
        connections = tuple(
            dict.fromkeys(e.connection_id for e in entries if e.connection_id)
        )
        keyed = not entries or any(not e.connection_id for e in entries)
        names = (provider,) if keyed and _hosted(provider) else ()
        try:
            return await asyncio.to_thread(undo.take, names, connections)
        except Exception:
            _LOG.warning("the removal cannot be undone", exc_info=True)
            return None

    async def _keep_for_undo(
        self,
        snapshot: ModelRemovalSnapshot | None,
        what: str,
        in_cloud: ModelCloudPart,
    ) -> bool:
        undo = self.removal_undo
        self._undo = None
        if snapshot is None or undo is None:
            return False
        try:
            await asyncio.to_thread(undo.seal, snapshot)
        except Exception:
            _LOG.warning("the removal cannot be undone", exc_info=True)
            return False
        self._undo = (
            snapshot,
            _now() + tui_design().feedback.undo_seconds,
            what,
            self.delegation_on,
            in_cloud,
        )
        return True

    def _emit(self, line: str) -> None:
        """A streamed command's output line, into the main log."""
        self._write(line)

    def _write(self, text: str | Text, kind: str = "") -> Text | str:
        """Write one line to the main log, and return it so a tab can show it too."""
        self._main().query_one("#output", OutputPane).write(text, kind=kind)
        if not self._started:  # the start screen makes room for it
            self.call_after_refresh(self._layout)
        return text

    #: A task typed before ctrl+p, given back when esc closes the menu.
    _before_menu: str = ""
    #: The page ctrl+p was pressed on: esc goes back to it (A23 f4, item 6).
    _menu_from: str = ""

    def _open_slash_menu(self) -> None:
        prompt = self._main().query_one("#prompt", Input)
        busy = self.screen is not self._main()  # the page did not close
        if not (busy or prompt.disabled or not prompt.display):
            if not prompt.value.startswith("/"):
                self._before_menu = prompt.value
                prompt.value = "/"
            prompt.cursor_position = len(prompt.value)
            prompt.focus()
        if self._at_work is not None:  # Ctrl+P is done when the menu is up
            self._go_behind(self._at_work, prompt, again=False)

    def _matches(self, query: str) -> list[ModelTuiCommand]:
        words = query.lower().split()
        local = [
            ModelTuiCommand(path=path, help=text, needs_terminal=False)
            for path, text in _shortcut_paths().items()
        ]
        by_path = {c.path: c for c in (*self._commands, *local)}
        pool = [
            by_path[path] for path in tui_design().customer_commands if path in by_path
        ]
        found = [e for e in pool if all(word in " ".join(e.path) for word in words)]
        # Stable: the design's order stays within each group (2026-12-05, "/de").
        first = words[0] if words else ""
        return sorted(found, key=lambda e: not " ".join(e.path).startswith(first))

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "prompt":  # #key and #url bubble up from a tab
            return
        # The palette lives on the main screen; a tab or modal may be on top
        # (self.query_one searches the active screen only: OMN-19998).
        palette = self._main().query_one("#palette", _CommandMenu)
        if not event.value.startswith("/"):
            palette.shown(False)
            if event.value:  # typed past the menu: nothing to give back
                self._before_menu = ""
            self._offer_files(event.input, palette)
        else:
            self._offered_files = None
            palette.fill(self._matches(event.value[1:])[:50])
        self._layout()

    def _offer_files(self, prompt: Input, palette: _CommandMenu) -> None:
        """The files that what is typed after an ``@`` can mean (AC202). A name that
        is whole leaves nothing to choose, so enter sends the task."""
        self._offered_in = (prompt.value, prompt.cursor_position)
        typed = typed_name(prompt.value[: prompt.cursor_position])
        if typed is None:
            self._offered_files = None  # the next ``@`` reads the folder again
        elif self._offered_files is None:
            self._offered_files = ()
            self.run_worker(self._read_files(prompt, palette), group="files")
        else:
            offered = files_offered(
                self._offered_files, typed, tui_design().files.offered
            )
            palette.fill(() if typed in offered else offered)

    async def _read_files(self, prompt: Input, palette: _CommandMenu) -> None:
        """Read the project's files, and offer those that are meant by then."""
        names = await on_daemon_thread(partial(names_here, tui_design().files.most))
        if self._offered_files is None:  # the ``@`` is gone
            return
        self._offered_files = names
        if self._offered_in != (prompt.value, prompt.cursor_position):
            return  # the cursor was moved, or what was typed since is still to come
        if names:
            self._offer_files(prompt, palette)
        else:
            palette.say(_say("files_none_here"))
        self._layout()

    def cursor_moved(self) -> None:
        """The menu of files is for the name being typed. Enter would put the file
        where the cursor is by now, so a cursor that is moved closes it."""
        prompt = self._main().query_one("#prompt", Input)
        if self._offered_files is not None and prompt.value == self._offered_in[0]:
            self._main().query_one("#palette", _CommandMenu).shown(False)
            self._layout()

    def _take_file(self) -> bool:
        """Put the marked file where the ``@`` is; whether one was marked."""
        name = self.query_one("#palette", _CommandMenu).chosen()
        if self._offered_files is None or not name:
            return False
        self._taken_files.add(name)
        prompt = self.query_one("#prompt", Input)
        before = prompt.value[: prompt.cursor_position]
        after = prompt.value[prompt.cursor_position :].removeprefix(" ")
        start = f"{before.removesuffix(typed_name(before) or '')}{name} "
        prompt.value = start + after
        prompt.cursor_position = len(start)
        return True

    def _block_step(self, delta: int) -> None:
        if self.screen is self._main():  # a tab owns the keys while it is open
            self._main().query_one("#output", OutputPane).step(delta)

    def action_block_up(self) -> None:
        self._block_step(-1)

    def action_block_down(self) -> None:
        self._block_step(1)

    def copy_to_clipboard(self, text: str) -> None:
        """Copy ``text``, and say so. Textual asks the terminal, which the Terminal of
        macOS ignores, so a program of the system gets it too (OMN-26620 AC219)."""
        self._copy(text, "copied")

    def action_copy_answer(self) -> None:
        """ctrl+y: the newest answer, as the model wrote it (OMN-26620 AC219)."""
        answer = self._main().query_one("#output", OutputPane).newest_answer()
        if answer:
            self._copy(answer, "copied_answer")
        else:
            self.toast(_say("copy_nothing"), "info")

    def _copy(self, text: str, said: str) -> None:
        super().copy_to_clipboard(text)

        async def by_a_program() -> None:
            if await on_daemon_thread(partial(copy_text, text)):
                self.toast(_say(said), "success")
            else:  # whether the terminal did it cannot be known
                self.toast(_say("copied_perhaps"), "info")

        _: Worker[None] = self.run_worker(by_a_program, group="copy")

    def action_toggle_debug(self) -> None:
        """F2 or /debug: show or hide the drawer of the running task's log."""
        drawer = self._main().query_one("#drawer", Static)
        drawer.display = not drawer.display
        self._render_drawer()
        self.fit_log()

    def _render_drawer(self) -> None:
        drawer = self._main().query_one("#drawer", Static)
        if not drawer.display:
            return
        lines = self._debug_lines[-12:] or [_say("debug_empty")]
        body = Text(_say("debug_title") + "\n", style=_style("accent", "bold"))
        body.append("\n".join(lines), style=_style("muted"))
        drawer.update(body)

    def _hear_progress(self, now: RunProgress) -> None:
        """The running task tells where it is, and its answer so far (AC196, AC197)."""
        model = _printable(now.model) if now.model else None
        self._progress = dataclasses.replace(now, model=model)
        self._step = ""  # a log line's first words
        with contextlib.suppress(NoMatches):  # the screen can be gone already
            self._render_activity()
            self._main().query_one("#output", OutputPane).unchecked(
                _printable(now.text)
            )

    def _debug_attempts(self, document: dict[str, object] | None) -> None:
        """After the run: each attempt the receipt names, with rung, model,
        retry kind and what the quality gate decided."""
        attempts = _find_attempts(document)
        for number, attempt in enumerate(attempts, start=1):
            self._debug_lines.append(
                _say(
                    "debug_attempt",
                    n=number,
                    backend=attempt.get("backend_id") or "?",
                    model=attempt.get("model_id") or "?",
                    kind=attempt.get("attempt_kind") or "?",
                    decision=attempt.get("acceptance_decision") or "?",
                    reason=attempt.get("acceptance_reason") or "?",
                )
            )
        self._render_drawer()

    def _quit_if_chosen(self, quit_now: bool | None) -> None:
        if quit_now:
            self.exit(0)

    def fit_log(self) -> None:
        """Leave two rows under a full log while the live line shows: the blank
        row above it and the line itself."""
        main = self._main()
        live = main.query_one("#activity", Static).display
        main.query_one("#output", OutputPane).styles.max_height = (
            max(1, main.query_one("#conversation").content_region.height - 2)
            if live
            else "100%"
        )

    def _roomy(self) -> bool:
        welcome = tui_design().welcome
        return (
            self.size.width >= welcome.min_width
            and self.size.height >= welcome.min_height
        )

    def _logo_until_a_task(self) -> bool:
        """Whether the big logo stands in a window that has no rows for it once there is
        a conversation (AC217)."""
        welcome = tui_design().welcome
        return (
            not self._started
            and not self._roomy()
            and self.size.width >= welcome.logo_min_width
            and self.size.height >= welcome.start_logo_min_height
        )

    def _home_plan(self) -> HomePlan:
        """Which guide and flow the home has room for (operator design 2026-12-06)."""
        return home_plan(
            self._status,
            self.size.width,
            self.size.height,
            roomy=self._roomy(),
            logo=self._logo_until_a_task(),
            printed=self._main().query_one("#output").virtual_size.height,
        )

    def _render_guide(self) -> None:
        """Draw the Setup guide with each step's state, and How it works (A23
        item 21; operator design 2026-12-06)."""
        main = self._main()
        if not main.query("#guide"):
            return
        plan = self._home_plan()
        motion = self.welcome_motion
        parts = motion.dress(
            home_parts(self._status, plan, self.size.width, motion.frame),
            self._status,
            plan.guide,
        )
        for name, text in parts.items():
            # R1-21: a part not mounted (a screen leaving) is left alone.
            for part in main.query(f"#{name}").results(Static):
                part.update(text)

    async def capture_command(self, argv: tuple[str, ...]) -> tuple[int, str, str]:
        """Run an onex command and return its exit code, output and error text.
        The Dashboard page runs its start and stop through here, so how they
        went is said in a toast and, for a window not looked at, on the desktop
        (AC27, AC28). A failure's toast is the page's own."""
        words = tui_design().dashboard
        name = {tuple(words.start): "start", tuple(words.stop): "stop"}.get(argv)
        started = time.monotonic()
        code, out, err = await self._runner.capture(argv)
        if name is not None:
            document = _last_json_object(out) or {}
            ok = not code and document.get("status") == "success"
            if ok:
                self._toast(
                    words.note_started if name == "start" else words.note_stopped,
                    ok=True,
                )
            self._notify_desktop(
                _say(f"notify_dashboard_{name}"), ok=ok, started=started
            )
        return code, out, err

    def get_css_variables(self) -> dict[str, str]:
        """Our themes define the chip fill; a built-in theme gets the same default."""
        variables = super().get_css_variables()
        colours = colours_for(self)
        # 2026-12-05: one set of colours; an ANSI theme's are ANSI names, so
        # no onex-dark grey stands on a light terminal (Amendment 23, AC155).
        for variable, token in ONEX_VARIABLES.items():
            variables[variable] = getattr(colours, token)
        variables.setdefault("chip", tui_design().theme.chip)
        variables.setdefault("muted", colours.muted)
        variables.setdefault("route-cheap", tui_design().theme.route_cheap)
        variables[TINT] = colours.select_tint or selection_tint(
            colours.accent, colours.surface
        )
        if not measurable(self.current_theme):
            # An ANSI theme marks the row by reverse video (Amendment 23,
            # item 43): no tint of onex-dark's behind the terminal's text.
            variables[TINT] = "ansi_default"
        return variables

    def _pulse_welcome(self) -> None:
        """One frame of the welcome's motion (E5), as its timer runs it; a
        frame after the app closed, or with the welcome hidden, does nothing."""
        self.welcome_motion.advance()

    def _bigmark(self) -> Text:
        """The large wordmark."""
        return welcome_renderable(diagram=False)

    def _who(self) -> Text:
        """The signed-in name at the top right, green; muted words when signed out.
        OMN-27629 C6: DEV or STAGING before it off prod, nothing on prod."""
        tone = "success" if self._status.signed_in else "muted"
        shown = header_name(self._status, self.person, _NAME_CELLS)
        who = Text(shown, style=_style(tone))
        badge = badge_for(self._environment[0])
        if not badge:
            return who
        return Text.assemble(
            (badge, _style("warning", "bold")), ("  " if shown else ""), who
        )

    def sign_command_failed(self, command: str) -> bool:
        """Count a failed `onex login`, `logout` or `settings` read; True from the
        second in a row, when "try again" is no longer a next step."""
        self._sign_failures[command] += 1
        return self._sign_failures[command] > 1

    def sign_command_worked(self, command: str) -> None:
        del self._sign_failures[command]

    def busy(self) -> bool:
        return self._active_task is not None

    def _esc_cancels(self) -> bool:
        """Whether Esc is for the task that runs, with no page or menu to close first."""
        main = self._main()
        return (
            self.screen is main and not main.query_one("#palette", _CommandMenu).display
        )

    def cancel_task(self, task: Worker[None] | None = None) -> None:
        """Cancel the running task, or only ``task``. One that has not taken its first
        step is cancelled right after it: before that it ends without a word, and onex
        stayed busy for good."""
        running = self._active_task
        if running is None or (task or running) is not running:
            return
        if self._task_begun:
            running.cancel()
        else:
            self.set_timer(0.01, partial(self.cancel_task, running))

    def kept_by_task(self) -> str | None:
        """The environment the header names while a task runs; None with no task."""
        return self._environment[0] if self.busy() else None

    def _draw_who(self) -> None:
        """Draw the name, unless the header is not there: starting or leaving."""
        if not self.screen_stack:
            return
        for who in self._main().query("#who").results(Static):
            who.update(self._who())

    def show_account(self, account: str | None) -> None:
        """Show the stored sign-in's name without waiting for a status read."""
        self._status = self._status.model_copy(
            update={"signed_in": account is not None, "account": account}
        )
        self._draw_who()

    def _finish_welcome(self) -> None:
        """A task was sent: the diagram gives the room to the conversation."""
        if self._started:
            return
        self._started = True
        self._main().query_one("#prompt", OfferingInput).offer(
            (tui_design().prompt_placeholder,)
        )
        self._layout()

    def _layout(self) -> None:
        """A roomy terminal gets the rounded prompt and, until the reader submits
        something, the welcome; a small one gets the big logo until then, and the
        compact header after it."""
        welcome = tui_design().welcome
        roomy, logo = self._roomy(), self._logo_until_a_task()
        main = self._main()
        if not main.query("#welcome"):  # a resize while the app closes
            return
        main.set_class(roomy, "-roomy")
        main.query_one("#output", OutputPane).fit(small=not roomy)
        main.query_one("#welcome").display = roomy or logo
        palette_open = main.query_one("#palette", OptionList).display
        # At the lowest height the open menu needs the one row that Textual leaves the
        # empty conversation where none is left.
        lowest = self.size.height == welcome.start_logo_min_height
        main.query_one("#conversation").display = not (logo and palette_open and lowest)
        # The open command menu needs the rows: the diagram gives them up.
        diagram = roomy and not self._started and not palette_open
        # Operator design 2026-12-06: the richest guide and flow that fit.
        plan = self._home_plan()
        main.query_one("#diagram").display = diagram and plan.flow is not None
        main.query_one("#diagram-title").display = diagram and plan.flow is not None
        main.query_one("#guide-wrap").display = diagram and plan.guide is not None
        # E1: the spare rows go above the guide and above How it works too.
        main.query_one("#guide-wrap").styles.margin = (1 + plan.gap, 0, 0, 0)
        main.query_one("#diagram-title").styles.margin = (1 + plan.gap, 0, 0, 0)
        # A23 f8 (AC133): below the welcome size the guide is still drawn, small.
        main.query_one("#guide-compact").display = (
            not roomy
            and not self._started
            and not palette_open
            and plan.guide is not None
            and self.size.height >= welcome.guide.compact_min_height
        )
        self._render_guide()
        self._render_next_step()
        main.query_one("#header").display = not (roomy or logo)
        # The strip repeats the status bar once the page has output (R1-07).
        main.query_one("#summary").display = not (roomy or logo or self._started)
        self.welcome_motion.sync()

    def _step_line(self, frame: str, now: RunProgress, seconds: int) -> Text:
        """The step in words, the time and the tokens (AC197). A long model name is
        cut in its middle, so the rest of the line stays on the screen."""
        activity = tui_design().activity
        tokens = ""
        if now.tokens:
            one = now.tokens == 1
            tokens = activity.tokens_one if one else activity.tokens
            tokens = tokens.format(count=now.tokens)
            tokens = (
                activity.tokens_about.format(tokens=tokens) if now.about else tokens
            )
        words: str = getattr(activity.steps, now.step)

        def line(model: str) -> Text:
            verb = words.format(model=model)
            return activity_renderable(frame, verb, seconds, tokens)

        model = now.model or ""
        room = self.size.width - 4 - line("").cell_len
        if cell_len(model) > room:
            model = cut_middle(Text(model), max(room, 2)).plain
        return line(model)

    def _render_activity(self) -> None:
        """The live line: a spinner frame, a verb and the seconds so far."""
        if not self.is_running:
            return
        activity = tui_design().activity
        frames = _spinner_frames()
        elapsed = time.monotonic() - self._task_started
        frame = frames[int(elapsed / activity.frame_seconds) % len(frames)]
        now = None if self._task_verb else self._progress
        if now is not None:
            line = self._step_line(frame, now, int(elapsed))
        else:
            verb = self._task_verb or self._step or activity.steps.starting
            line = activity_renderable(frame, verb, int(elapsed))
        if self._task_verb == _say("signing_out"):  # a moment: no timer, no cancel
            line = Text(
                _say("signing_out_line", frame=frame, verb=self._task_verb),
                style=_style("muted"),
            )
        if activity.flow and not self._task_verb:
            read = self._status.model if self._status_read else None
            model = (now.model if now else None) or read or activity.flow_auto
            stops = [stop.format(model=model) for stop in activity.flow]
            flow = flow_renderable(int(elapsed / activity.frame_seconds), stops)
            # Only when it fits: a narrow window keeps the line on one row.
            if len(line) + 3 + len(flow) <= self.size.width - 4:
                line.append("   ")
                line.append_text(flow)
        # A tick can land after the main screen is torn down: nothing to draw.
        with contextlib.suppress(NoMatches, IndexError):
            self._main().query_one("#activity", Static).update(line)

    def action_close_palette(self) -> None:
        self.query_one("#palette", _CommandMenu).shown(False)
        self._layout()

    def _recall_entry(self, step: int) -> None:
        """Arrow keys walk earlier entries. Past the newest is what was typed, and past
        that, with nothing typed, the task that is offered."""
        prompt = self._main().query_one("#prompt", Input)
        if self._recall_steps is not None and (self._recall_steps or step < 0):
            if not self._recall_steps:
                read = partial(self._read_earlier, prompt.value)
                _: Worker[None] = self.run_worker(read)
            self._recall_steps.append(step)
            return
        if prompt.value != self._recalled:  # typed since the last of these keys
            self._typed = self._recalled = prompt.value
            self._recall = min(self._recall, len(self._history))
        entries = [*self._history, self._typed]
        if not self._typed:
            entries += filter(None, [self._offered_example()])
        at = max(0, min(len(entries) - 1, self._recall + step))
        if at != self._recall:
            self._recall = at
            prompt.value = self._recalled = entries[at]
            prompt.cursor_position = len(prompt.value)

    async def _read_earlier(self, typed: str) -> None:
        """Put the tasks of earlier days before the entries of today, then do what the
        arrow keys asked for meanwhile, unless something else was typed since."""
        earlier: list[str] = []
        try:
            earlier = await on_daemon_thread(partial(earlier_tasks, self._opened))
        except HistoryUnreadableError as error:  # /resume says it
            _LOG.warning("the task history could not be read: %r", error)
        self._history[:0] = earlier
        self._recall += len(earlier)
        steps, self._recall_steps = self._recall_steps or [], None
        if self._main().query_one("#prompt", Input).value == typed:
            for step in steps:
                self._recall_entry(step)

    def _cloud_where(self) -> str:
        """DEV or STAGING off prod; OmniNode on prod."""
        return badge_for(self._environment[0]) or "OmniNode"

    def _cloud_blocked(self) -> str | None:
        """The onex TUI's own line for why cloud cannot run here, or None
        (OMN-27629 E1-E5): read from ~/.onex only, never the network."""
        why = cloud_blocker()
        if why == CLOUD_SIGN_IN_FIRST and sign_in_ended():
            why = "cloud_sign_in_ended"  # OMN-27629 AC15
        return None if why is None else _say(why, where=self._cloud_where())

    def cloud_in_use(self) -> str:
        """OmniNode Cloud by its name while a task can go there, typed here or asked in
        Claude Code; "" otherwise (OMN-26620 AC220)."""
        if not (self._cloud or cloud_saved()) or cloud_blocker() is not None:
            return ""
        badge = badge_for(self._environment[0])
        where = _say("mode_cloud_where", badge=badge) if badge else ""
        return _say("privacy_cloud", where=where)

    def leave_cloud(self) -> None:
        """The next task stays off OmniNode Cloud, typed here or asked in Claude Code."""
        self._cloud = False
        # A choice that cannot be saved does no harm: what closed the cloud holds.
        with contextlib.suppress(OSError):
            if cloud_saved():
                save_cloud(False)
        self.refresh_status_soon()

    def _mode_segment(self) -> tuple[str, str] | None:
        """Where the next task runs, first on the status bar: Local or Cloud."""
        if not self._cloud:
            return (_say("mode_local"), _style("success", "bold"))
        badge = badge_for(self._environment[0])
        where = _say("mode_cloud_where", badge=badge) if badge else ""
        return (
            _say(
                "mode_cloud",
                where=where,
                task_type=self._cloud_result_type or self._cloud_type,
            ),
            _style("accent", "bold"),
        )

    def _palette_choice(self, text: str) -> str:
        """Enter on a partly typed command runs the highlighted palette entry."""
        palette = self.query_one("#palette", OptionList)
        if not (text.startswith("/") and palette.display and " " not in text):
            return text
        words = text[1:].split()
        exact = (
            tui_design().shortcut_for(words) is not None
            or self._resolve(words) is not None
        )
        if exact or palette.highlighted is None:
            return text
        return f"/{palette.get_option_at_index(palette.highlighted).id}"

    def _names_a_command(self, words: list[str]) -> bool:
        """Whether ``words`` start with a real onex command the TUI did not load.

        Only the commands on the path are loaded, and only now (OMN-26688).
        """
        command: click.Command = self._cli_root
        ctx = click.Context(command, info_name=PROGRAM)
        found = False
        path: tuple[str, ...] = ()
        for word in words:
            path = (*path, word)
            # A command a page shortcut shadows is still a real one: "/config
            # list" is the onex CLI's, run in a terminal (A23 item 23).
            shadowed = tui_design().shortcut_for([word]) is not None and len(path) == 1
            if not isinstance(command, click.Group) or (
                tui_design().replaces(path) and not shadowed
            ):
                break
            if word in getattr(command, "commands", {}):
                # A lazy extension may already have been loaded by another
                # command, then hidden again when the operator switch clears.
                found = True
                break
            lazy_names = {
                *getattr(command, "_lazy_commands", {}),
                *getattr(command, "_lazy_extensions", {}),
            }
            if word in lazy_names:
                # The root CLI advertises some commands as hidden. They are
                # real command paths, but resolving one would load it just to
                # hide it again.
                found = True
                break
            try:
                sub = command.get_command(ctx, word)
            except Exception:  # an extension that fails to load names nothing
                break
            if sub is None:
                break
            if sub.hidden:
                found = True
                break
            ctx = click.Context(sub, parent=ctx, info_name=word)
            command = sub
            # The group itself is a real command path even when this root is
            # a partial test root and does not load the requested subcommand.
            found = True
        return found

    def _resolve(self, words: list[str]) -> ModelTuiCommand | None:
        known = {entry.path: entry for entry in self._commands}
        for size in range(len(words), 0, -1):
            entry = known.get(tuple(words[:size]))
            if entry is not None:
                return entry
        return None

    def _allowed_while_gated(self, text: str) -> bool:
        """Behind the sign-in screen only /update and quit run (OMN-25070 0.0.4,
        B1): an onex that cannot sign in must still be able to update itself."""
        if _quits(text):
            return True
        if not text.startswith("/"):
            return False
        try:
            words = shlex.split(text[1:])
        except ValueError:
            return False
        shortcut = tui_design().shortcut_for(words)
        return shortcut is not None and shortcut.action in ("update", "quit")

    def _open_page_at_top(self, pane: OutputPane, first: int) -> None:
        pane.release_anchor()
        self._show_page_top(pane, first)

    def _show_page_top(self, pane: OutputPane, first: int) -> None:
        """Scroll so the page written from block ``first`` shows from its top."""
        blocks = pane.blocks
        if first < len(blocks):
            pane.scroll_to_widget(blocks[first], top=True, animate=False)

    def _in_terminal(self, argv: tuple[str, ...]) -> int:
        # Ctrl+C goes to both foreground processes. A caught signal resets on
        # exec, so the child keeps its normal interrupt and the TUI stays open.
        previous = signal.signal(signal.SIGINT, lambda _signum, _frame: None)
        try:
            try:
                with self.suspend():
                    return self._runner.in_terminal(argv)
            except SuspendNotSupported:
                return self._runner.in_terminal(argv)
        finally:
            signal.signal(signal.SIGINT, previous)

    def runner_for_screens(self) -> ProtocolTuiRunner:
        """The command runner a window opened from Settings uses."""
        return self._runner

    async def _first_selection(self) -> ModelTuiSelection:
        """The start-up read if it worked, else a read now, else nothing yet:
        a tab always opens, and refreshes its setup when it can be read.
        Tabs opened while it runs all wait on the same read."""
        warming = self._warming
        if warming is not None:
            with contextlib.suppress(Exception):
                return await warming
        try:
            return await self.load_selection()
        except Exception:  # an unreadable setup must not keep the tab shut
            return ModelTuiSelection()

    def must_sign_in(self) -> bool:
        """Whether this install needs a sign-in before continuing."""
        return sign_in_required() and self.signed_out()

    def signed_out(self) -> bool:
        """Whether nobody is signed in; before a status read, the stored sign-in says."""
        if self._status.signed_in is None:
            return signed_in_account() is None
        return not self._status.signed_in

    def _sign_in_verb(self, command: str) -> str:
        return _say("signing_in" if command == "login" else "signing_out")

    @property
    def delegation_on(self) -> bool:
        return self._status.delegation == "hook"

    def _say_removal(self, outcome: Text, *, ok: bool, undoable: bool) -> None:
        if not (ok and undoable):
            self._toast(outcome, ok=ok, fix="fix_doctor")
            return
        seconds = tui_design().feedback.undo_seconds
        hint = _say("undo_hint", seconds=f"{seconds:g}")
        self.toast(
            f"{outcome.plain}\n{hint}",
            "success",
            title=_say("toast_done"),
            seconds=seconds,
        )

    async def _server_said(
        self, base: str, models: tuple[str, ...]
    ) -> dict[str, ModelLocalServerDetails]:
        """What a server says about its models, asked again only after a while."""
        key = (base, models)
        remembered = self._said.get(key)
        keep = float(
            _lazy(_CATALOG).catalog_config()["local_servers"]["remember_seconds"]
        )
        if remembered is not None and time.monotonic() - remembered[0] < keep:
            return remembered[1]
        said = await asyncio.to_thread(_safe_server, self._read_server, base, models)
        if said:  # an unreachable server is asked again next time
            self._said[key] = (time.monotonic(), said)
        return said

    def get_theme_variable_defaults(self) -> dict[str, str]:
        """onex's own variables for a theme that does not set them, such as
        the kept ANSI themes (OMN-26688: the delegation toggle's colours)."""
        theme = tui_design().theme
        return {
            **super().get_theme_variable_defaults(),
            "muted": theme.muted,
            "toggle-on": theme.toggle_on,
            "toggle-off": theme.toggle_off,
            TINT: selection_tint(theme.accent, theme.surface),
        }

    async def docker_start(self) -> Text:
        """Start the shipped compose project and retain the last start output."""
        from omnimarket.nodes.node_onboarding_clean_vm_walk_effect.handlers.receipt_redaction import (
            redact,
        )

        words = tui_design().docker
        started = time.monotonic()
        # `onex stack start` starts Docker first where it can (amendment 24, AC159).
        code, out, _err = await self._runner.capture(tuple(words.start))
        report = _last_json_object(out) or {}
        if report.get("ok") is not True:
            code = code or 1
        # The cause in onex's words, never docker's (f35, item 1; AC164), with
        # this page's own key, as before amendment 24.
        note = words.started
        self.docker_start_reason = ""
        self.docker_start_settled = False
        if code:
            cause, problem = report.get("cause"), report.get("problem")
            if isinstance(cause, str) and cause:
                note = cause
                self.docker_start_reason = note
            elif problem in ("permission", "unavailable"):
                note = _say(f"docker_{problem}")
                self.docker_start_reason = note
            else:
                note = words.failed
        output = report.get("log")
        output = output.strip() if isinstance(output, str) else ""
        self.docker_log = redact(Text.from_ansi(output).plain) if output else note
        self.docker_note = note
        self._toast(note, ok=not code)
        self._notify_desktop(_say("notify_docker_start"), ok=not code, started=started)
        return Text(note, style=_style("warning" if code else "success"))

    async def docker_state(self) -> tuple[tuple[str, str], ...]:
        """Read the service list, availability and start time together."""
        words = tui_design().docker
        try:
            code, out, err = await self._runner.capture(tuple(words.status))
        except OSError:
            code, out, err = 1, "", ""
        report = _last_json_object(out) or {}
        found = report.get("stack")
        problem = report.get("problem")
        self.docker_problem = None
        if code and not problem:
            from omnimarket.nodes.node_onex_setup_effect.cli_stack import engine_problem

            problem = engine_problem(code, err or out)
        if problem in ("permission", "unavailable"):
            self.docker_problem = f"docker_{problem}"
            if problem == "unavailable" and report.get("docker") == "missing":
                self.docker_problem = "docker_missing"  # OMN-26689 AC2: its own cause
        elif code or problem or not isinstance(found, list):
            self.docker_problem = "docker_unreadable"

        self.docker_since = None
        started = report.get("started_at")
        if isinstance(started, str):
            with contextlib.suppress(ValueError, OverflowError):
                self.docker_since = datetime.fromisoformat(started).astimezone()
        self._stack_last = tuple(
            (str(row["name"]), str(row["state"]))
            for row in (found if isinstance(found, list) else [])
            if isinstance(row, dict) and "name" in row and "state" in row
        )
        self.refresh_shell()
        return self._stack_last

    async def docker_stop(self, *, quit_docker: bool = False) -> Text:
        """Stop the stack without replacing the last start log; with
        ``quit_docker`` Docker Desktop is quit too (amendment 24, AC160)."""
        words = tui_design().docker
        started = time.monotonic()
        argv = words.stop_docker if quit_docker else words.stop
        code, out, _err = await self._runner.capture(tuple(argv))
        # `onex stack stop --json` says what happened in onex's words: its note
        # (a failed quit of Docker says so, not "did not stop") and its problem.
        report = _last_json_object(out) or {}
        ok = not code and report.get("ok") is True
        said, problem = report.get("note"), report.get("problem")
        self._notify_desktop(_say("notify_docker_stop"), ok=ok, started=started)
        if not ok:
            if problem in ("permission", "unavailable"):
                reason = _say(f"docker_{problem}")
            elif isinstance(said, str) and said:
                reason = said
            else:
                reason = _say("docker_stop_failed")
            self._toast(reason, ok=False)
            return Text(reason, style=_style("warning"))
        done = said if isinstance(said, str) and said else words.stopped
        self._toast(done, ok=True)
        return Text(done, style=_style("success"))

    async def docker_action(self, name: str) -> Text:
        """Restart or reset the stack through `onex stack` (amendment 24, AC161).
        A failure is onex's own sentence; docker's text is never shown (AC164)."""
        words = tui_design().docker
        argv = {"restart": words.restart, "reset": words.reset}[name]
        code, out, _err = await self._runner.capture(tuple(argv))
        report = _last_json_object(out) or {}
        ok = not code and report.get("ok") is True
        said, problem, cause = (
            report.get("note"),
            report.get("problem"),
            report.get("cause"),
        )
        done = {"restart": "stack_restarted", "reset": "stack_reset_done"}[name]
        if ok:
            note = said if isinstance(said, str) and said else _say(done)
        elif isinstance(cause, str) and cause:
            note = cause
        elif problem in ("permission", "unavailable"):
            note = _say(f"docker_{problem}")
        else:
            # The key's own sentence: it names the key that retries (AC164).
            note = _say(f"docker_{name}_failed")
        self._toast(note, ok=ok)
        return Text(note, style=_style("success" if ok else "warning"))

    async def docker_logs(self) -> tuple[int, str]:
        """`onex stack logs`: its exit code and the lines of both services, each
        under its onex name (AC162)."""
        code, out, _err = await self._runner.capture(tuple(tui_design().docker.logs))
        return code, out

    async def dashboard_state(self) -> dict[str, object]:
        """`onex dashboard status --json`: the dashboard's real state. The first
        call takes the read started with the app; later ones read again."""
        warm, self._dashboard_warm = self._dashboard_warm, None
        state: dict[str, object] | None = None
        if warm is not None:
            with contextlib.suppress(Exception):
                state = await warm
        if state is None:
            state = await self._read_dashboard()
        self._dashboard_last = state
        return state

    def remember_dashboard(self, state: dict[str, object]) -> None:
        """A start or stop reply: the state as it is now, shown on the next open."""
        self._dashboard_last = state

    def dashboard_last(self) -> dict[str, object] | None:
        """The dashboard state as last read, or ``None`` before any read."""
        return self._dashboard_last

    async def _read_dashboard(self) -> dict[str, object]:
        _, out, _ = await self._runner.capture(tuple(tui_design().dashboard.status))
        return _last_json_object(out) or {}

    async def dashboard_action(self, name: str) -> Text:
        """Start, open or stop the dashboard; the outcome is returned and pops up."""
        words = tui_design().dashboard
        argv = {"start": words.start, "open": words.open, "stop": words.stop}[name]
        code, out, err = await self._runner.capture(tuple(argv))
        document = _last_json_object(out) or {}
        evidence = document.get("evidence")
        found = evidence if isinstance(evidence, Mapping) else {}
        ok = not code and (
            document.get("status") == "success"
            or (name == "open" and bool(document.get("opened")))
        )
        glyphs = tui_design().glyphs
        if ok:
            done = {"start": words.started, "open": words.opened, "stop": words.stopped}
            line = Text(
                f"{glyphs.done} "
                + done[name].format(
                    url=found.get("url") or document.get("opened") or ""
                ),
                style=_style("success"),
            )
        else:
            raw = str(document.get("fix") or _last_line(out, err))
            reason = raw.removeprefix("Error: ")
            _LOG.warning("dashboard %s failed: %s", name, raw)
            # onex's own sentences are shown as they are; any other line (a
            # Python or docker one) stays in the log (T3-F3).
            if not (
                document.get("fix")
                or is_dashboard_sentence(reason)
                or reason.startswith("No browser could be opened here.")
            ):
                reason = _say("dash_action_failed_reason")
            line = Text(
                f"{glyphs.failed} " + words.failed.format(action=name, reason=reason),
                style=_style("error"),
            )
        self._toast(line, ok=ok)
        return line

    async def _goes_along(self, typed: str, *, cloud: bool) -> Sending | None:
        """The task in ``typed`` with what the model gets beside it: the files it
        names, the texts pasted into it, and for a follow-up the answers before it
        (AC201, AC202, AC207). None when there is nothing to follow, or a file or a
        text cannot go along: then it is said why, and what was typed is given back to
        change it."""
        sizes = tui_design().goes_along
        if cloud and self._cloud_person != (person := signed_in_account()):
            self._cloud_person = person
            if self._talk.cloud:  # somebody else asked those
                self._talk = Talk()
        talk = self._talk
        task, follows = asked(typed)
        if follows and (why := talk.refusal(task, cloud=cloud)):
            self._write(Text(_say(why), style=_style("warning")))
            self._give_back(typed)
            return None
        files, refused = await on_daemon_thread(
            partial(files_of, task, self._taken_files)
        )
        texts = self.pasted.named_in(task)
        whole = TaskContext(files=files, texts=texts)
        if follows:
            whole = dataclasses.replace(
                whole, earlier=talk.answers, answered_at=talk.answered_at
            )
        context = fitting(whole, task, sizes.most, sizes.earlier)
        refused |= {file.path: "large" for file in files if file not in context.files}
        why_not = [
            _say(f"file_{reason}", file=_printable(name))
            for name, reason in refused.items()
        ]
        why_not += [
            _say("pasted_large", mark=text.mark)
            for text in texts
            if text not in context.texts
        ]
        for said in why_not:
            self._write(Text(said, style=_style("warning")))
        if why_not:
            self._give_back(typed)
            return None
        if files:
            names = ", ".join(_printable(file.path) for file in files)
            self._write(
                Text(_say("files_go_along", files=names), style=_style("muted"))
            )
        if context.earlier:
            self._write(
                Text(
                    _say("answers_go_along", count=len(context.earlier)),
                    style=_style("muted"),
                )
            )
        elif whole.earlier:
            self._write(Text(_say("answer_left_out"), style=_style("warning")))
        return Sending(task, context, talk, follows)

    def _give_back(self, typed: str) -> None:
        """``typed`` stands in the prompt again, unless something was typed since."""
        prompt = self._main().query_one("#prompt", Input)
        if not prompt.value:
            prompt.value = typed
            prompt.cursor_position = len(typed)

    def _was_answered(
        self, sent: Sending, answer: str, *, cloud: bool, address: object = ""
    ) -> None:
        """A follow-up now goes on from this answer, which ``address`` gave, unless
        /clear came since the task was sent: then the talk it belongs to is over."""
        if sent.talk is self._talk:
            at = server_in(str(address or ""))
            self._talk = sent.answered(answer, cloud=cloud, at=at)
            self._main().query_one("#prompt", OfferingInput).offer(
                (tui_design().prompt_follow_up,)
            )

    def session_to_keep(self, kept: ModelKeptSession) -> ModelKeptSession:
        """``kept`` with what goes on after a restart besides the output (AC233)."""
        prompt = self._main().query_one("#prompt", Input)
        # ctrl+p put its own "/" over what was typed: that is given back.
        typed = self._before_menu or prompt.value
        cursor = len(typed) if self._before_menu else prompt.cursor_position
        said = (typed, *self._history, self.kept_task or "")
        written = (*said, *(block.plain for block in kept.blocks))
        pasted = {
            one.mark: one.text
            for words in written
            for one in self.pasted.named_in(words)
        }
        return kept.model_copy(
            update={
                "typed": typed,
                "cursor": cursor,
                "history": tuple(self._history),
                "earlier_read": self._recall_steps is None,
                "talk": self._talk,
                "cloud_person": self._cloud_person,
                "pasted": tuple(pasted.items()),
                "taken_files": tuple(
                    name
                    for name in sorted(self._taken_files)
                    if any(name in words for words in said)
                ),
                "opened": self._opened,
                "done": tuple(self.tasks_done),
                "kept_task": self.kept_task,
                "started": self._started,
                "offer_copy": bool(self._last_run),
            }
        )

    def take_back(self, kept: ModelKeptSession) -> None:
        """Go on with what ``session_to_keep`` kept; the output is shown already."""
        for mark, text in kept.pasted:
            self.pasted.keep(mark, text)
        self._taken_files.update(kept.taken_files)
        self._history[:0] = kept.history
        self._recall = len(self._history)
        if kept.earlier_read:  # once is enough
            self._recall_steps = None
        self._talk, self._cloud_person = kept.talk, kept.cloud_person
        self._opened = kept.opened or self._opened
        self.tasks_done[:0] = kept.done
        self.kept_task = kept.kept_task
        if kept.started:
            self._finish_welcome()
        prompt = self._main().query_one("#prompt", OfferingInput)
        if self._talk.answers:
            prompt.offer((tui_design().prompt_follow_up,))
        if not prompt.value:
            prompt.value = kept.typed
            # Once the prompt has its focus, which puts the cursor at the end.
            self.call_after_refresh(setattr, prompt, "cursor_position", kept.cursor)
        if kept.offer_copy:
            self._offer_to_copy(kept.last_run)
        self.call_after_refresh(self._layout)

    # What only the whole onex TUI can do, for it knows the pages.

    @abstractmethod
    def open_section(self, name: str) -> None:
        """A section clicked in the sidebar."""

    @abstractmethod
    async def undo_removal(self) -> Text | None:
        """Put the last removal back as it was (AC27)."""

    @abstractmethod
    def run_sign_in(self, screen: ProtocolSignIn, argv: tuple[str, ...]) -> None:
        """Run a sign-in command for the sign-in screen."""

    @abstractmethod
    def updates_chosen(self, choice: Choice) -> None:
        """The person chose in the settings what onex does about new versions (AC234)."""

    @abstractmethod
    def _offer_to_copy(self, run: str) -> None:
        """The bottom line after a task: the key that copies its answer."""

    @abstractmethod
    def sync_gate(self) -> None:
        """Show the sign-in screen while nobody is signed in, and close it after."""

    @abstractmethod
    async def run_typed(self, value: str) -> None:
        """Run what was typed on the sign-in screen."""

    @abstractmethod
    async def open_tab(self, name: str) -> None:
        """Open /config, /model or /delegation from the main screen."""

    @abstractmethod
    async def sign_out(self) -> None:
        """/logout, as Settings' Sign out button runs it (A23 item 38)."""

    def change_page(self, go: Callable[[], Coroutine[None, None, None]]) -> None:
        """Run ``go``, which opens a page; a newer change calls it off, also one that
        comes at the same moment: four quick Tabs open the fourth page (K7). It is the
        function, not its coroutine: one called off before it has begun leaves "was
        never awaited" on the terminal."""

        async def in_a_moment() -> None:
            await asyncio.sleep(0)  # onex begins a task at once, before the next key
            await go()

        _: Worker[None] = self.run_worker(in_a_moment, exclusive=True, group="tabs")

    @abstractmethod
    async def open_add_models(
        self,
        provider: str | None = None,
        *,
        url: str | None = None,
        key: SecretStr | None = None,
        tested: TestedCatalog | None = None,
    ) -> None:
        """The Model tab's add-models screen on ``provider``, in place of the open tab."""

    @abstractmethod
    async def switch_tab(self, name: str) -> None:
        """Swap the open tab for another."""

    @abstractmethod
    def refresh_status_soon(self) -> None:
        """Read the status again, for a screen that changed the sign-in."""

    @abstractmethod
    def offer_stay_signed_in(self) -> None:
        """After a short sign-in, offer the long-lived one (OMN-27629 AC15)."""

    @abstractmethod
    async def apply_setup(
        self,
        choices: tuple[ModelTuiSetupChoice, ...] | None,
        progress: Callable[[str], None] | None = None,
    ) -> Text | str | None:
        """Store each choice's models with `onex models add` (OMN-23413."""

    @abstractmethod
    async def offer_in_cloud(
        self,
        keys: Sequence[ModelSetupCloudKey],
        progress: Callable[[str], None] | None,
        on_its_way: Callable[[bool], None] | None = None,
    ) -> tuple[Text, ...]:
        """Offer keys that passed their test for cloud tasks too (OMN-27629 AC16);
        every page that saves one asks through here, and shows the lines it returns.
        ``on_its_way`` is for an action that Esc may stop until the yes."""

    @abstractmethod
    async def computer_on_page(self) -> None:
        """After a change of the providers, before a page closes (OMN-28737 AC10)."""

    @abstractmethod
    async def test_provider(self, provider: str, *, every: bool = False) -> Text:
        """One real delegation for ``provider``, as `onex models test` runs it, or with ``every`` one for each of its models, named connections included (OMN-26620 AC68)."""

    @abstractmethod
    async def test_models_of(self, provider: str) -> Text:
        """The Models page's test (OMN-26620 AC75)."""

    @abstractmethod
    async def remove_provider(
        self,
        provider: str,
        url: str | None,
        *,
        allow_last: bool = False,
        entries: Sequence[ModelCatalogEntry] = (),
    ) -> Text:
        """Remove a provider's models through the CLI's own remove."""

    @abstractmethod
    async def load_selection(self) -> ModelTuiSelection:
        """The selected models, read through the CLI's own JSON (no second engine)."""

    @abstractmethod
    async def apply_delegation(
        self, choice: ModelTuiDelegationChoice | None
    ) -> Text | str | None:
        """Run the switch's commands."""

    @abstractmethod
    async def claude_code(self) -> tuple[str, str]:
        """Whether Claude Code is installed and signed in, from setup's own check."""

    @abstractmethod
    async def remove_model(
        self,
        entry: ModelCatalogEntry,
        *,
        whole: bool = False,
        last: bool = False,
    ) -> Text | str:
        """Remove one model through the CLI."""

    @abstractmethod
    async def apply_model(self, picked: tuple[str, str, str]) -> Text | str:
        """Make a model first, or Auto."""
