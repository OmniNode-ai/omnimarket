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

import ast
import asyncio
import contextlib
import dataclasses
import functools
import importlib
import importlib.metadata
import json
import logging
import math
import os
import re
import shlex
import shutil
import signal
import sys
import textwrap
import time
import unicodedata
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Protocol,
    TypeVar,
    cast,
)
from urllib.parse import urlparse

import click
from omnibase_core.cli.cli_user_config import user_config_path
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import BaseModel, ConfigDict, SecretStr
from rich.cells import cell_len, set_cell_size
from rich.console import Console, ConsoleOptions, Group, RenderableType
from rich.console import RenderResult as ConsoleResult
from rich.markdown import CodeBlock, Heading, Markdown, MarkdownElement
from rich.markup import escape
from rich.rule import Rule
from rich.style import Style
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from rich.theme import Theme as RichTheme
from textual import events, on
from textual.app import (
    App,
    ComposeResult,
    SuspendNotSupported,
    SystemCommand,
)
from textual.await_complete import AwaitComplete
from textual.binding import Binding, BindingType
from textual.color import Color
from textual.containers import (
    Container,
    Horizontal,
    ScrollableContainer,
    Vertical,
    VerticalScroll,
)
from textual.content import Content
from textual.coordinate import Coordinate
from textual.css.query import NoMatches
from textual.driver import Driver
from textual.message import Message
from textual.notifications import Notification, SeverityLevel
from textual.screen import ModalScreen, Screen
from textual.theme import Theme
from textual.timer import Timer
from textual.visual import VisualType
from textual.widget import Widget
from textual.widgets import (
    Button,
    Collapsible,
    DataTable,
    Input,
    OptionList,
    RadioButton,
    RadioSet,
    Static,
    Switch,
)
from textual.widgets.option_list import Option, OptionDoesNotExist
from textual.worker import Worker

from omnimarket.enums.enum_dashboard_start_fault import (
    UPDATING_LOCAL_DATA,
    is_dashboard_sentence,
)
from omnimarket.handlers.model_failure_words import plain_failure
from omnimarket.handlers.routing.openrouter_routers import is_openrouter_router
from omnimarket.handlers.routing.provider_feature_flags import provider_turned_off
from omnimarket.handlers.run_progress import RunProgress
from omnimarket.models.model_catalog_entry import Deployment, ModelCatalogEntry
from omnimarket.models.model_local_server_details import ModelLocalServerDetails
from omnimarket.nodes.node_onex_setup_effect import cli_config_page
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    CLOUD_SIGN_IN_FIRST,
    cloud_blocker,
    cloud_failure_line,
    cloud_failure_turns_off,
    cloud_ready,
    cloud_reason_turns_off,
    cloud_refusal_line,
    cloud_runs_dir,
    cloud_saved,
    next_task_type,
    recent_cloud_runs,
    run_environment,
    runs_today,
    save_cloud,
    task_types,
    team_run,
)
from omnimarket.nodes.node_onex_setup_effect.cli_config_page import (
    GivenModel,
    found_details,
    provider_state,
    where_words,
)
from omnimarket.nodes.node_onex_setup_effect.cli_config_page import (
    details as config_details,
)
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import (
    bar_chart,
    big_number,
    keys_line,
    unmeasured_words,
    week_figures,
    week_tiles,
)
from omnimarket.nodes.node_onex_setup_effect.cli_delegation_page import (
    switch_box,
)
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import (
    NotificationStore,
    RemovalUndo,
    SlowJob,
    ToastApp,
    ToastStack,
    terminal_notification,
)
from omnimarket.nodes.node_onex_setup_effect.cli_history import (
    HistoryUnreadableError,
    PastTask,
    history_path,
    read_history,
    search,
)
from omnimarket.nodes.node_onex_setup_effect.cli_model_page import (
    ShownModel,
    why,
)
from omnimarket.nodes.node_onex_setup_effect.cli_model_page import (
    details as model_details,
)
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import (
    ModelTable,
    ProviderModelTable,
    context_words,
    cut_middle,
    entry_key,
    model_title,
    price_pair,
    provider_name,
    row_status,
)
from omnimarket.nodes.node_onex_setup_effect.cli_selection import (
    INDENT,
    SELECT,
    TINT,
    RowBar,
    SelectList,
    SelectTable,
    prefix,
    selection_css,
)
from omnimarket.nodes.node_onex_setup_effect.cli_selection import (
    tint as selection_tint,
)
from omnimarket.nodes.node_onex_setup_effect.cli_shell import (
    FULL_WIDTH,
    HintLine,
    PageHead,
    Panel,
    SectionState,
    SettingRow,
    TabBar,
    setting_column,
)
from omnimarket.nodes.node_onex_setup_effect.cli_shell import (
    say as shell_say,
)
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import (
    DASH,
    DOCKER_STARTING,
    MODELS_FIRST,
    PROGRAM,
    STATE_DONE,
    STATE_OFF,
    STATE_ON,
    STATE_RUNNING,
    DelegationState,
)
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import (
    INTERNAL_WORDS as _INTERNAL_WORDS,
)
from omnimarket.nodes.node_onex_setup_effect.cli_task_failure import task_failure
from omnimarket.nodes.node_onex_setup_effect.cli_task_mark import marking_cause
from omnimarket.nodes.node_onex_setup_effect.cli_theme import (
    ONEX_VARIABLES,
    active_colours,
    best_ink,
    built_in_tokens,
    colours_for,
    legible,
    measurable,
    recolour,
    restore_truecolour,
    theme_label,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import (
    style as _style,
)
from omnimarket.nodes.node_onex_setup_effect.cli_toggle import ToggleSwitch
from omnimarket.nodes.node_onex_setup_effect.cli_welcome_cards import (
    HomePlan,
    flow_diagram,
    home_parts,
    home_plan,
    next_step,
    setup_cards,
)
from omnimarket.nodes.node_onex_setup_effect.cli_welcome_motion import (
    MotionSwitch,
    WelcomeMotion,
)
from omnimarket.nodes.node_onex_setup_effect.dashboard_updating import (
    dashboard_updating,
)
from omnimarket.nodes.node_onex_setup_effect.doctor_page import (
    DoctorPage,
    render_doctor_page,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_command import (
    SEPARATE_RUNS,
    HandlerOnexCommand,
    stop_and_reap_running,
    stop_running,
)
from omnimarket.nodes.node_onex_setup_effect.metering_page import (
    MeteringSummary,
    parse_metering,
)
from omnimarket.nodes.node_onex_setup_effect.model_readiness import models_that_can_run
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    ModelSetupPickerProvider,
    setup_provider_traits,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    ModelTuiDelegationAgent,
    ModelTuiFooterKey,
    ModelTuiTheme,
    tui_design,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_status import (
    ModelTuiStatus,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiModelUse,
    ModelTuiTask,
    ModelTuiUsage,
)
from omnimarket.nodes.node_onex_setup_effect.plain_messages import (
    plain_message,
)
from omnimarket.nodes.node_onex_sign_in_effect.cli import (
    choose_local_only,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    badge_for,
)

if TYPE_CHECKING:
    from textual.geometry import Size

    from omnimarket.handlers.model_catalog import ModelsDevIndex
    from omnimarket.handlers.model_removal_undo import ModelRemovalSnapshot
    from omnimarket.handlers.routing.byok_model_listing import (
        ModelByokListedModel,
        ModelByokModelListing,
    )
    from omnimarket.handlers.routing.local_byok_route import LocalModelRecheck
    from omnimarket.models.model_local_server import ModelFoundServer
    from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
        HandlerOnexUpdate,
    )

#: Loaded on first use, not at start: importing them pulls in the inference stack,
#: about 1.6 s of the TUI's 2.1 s start (measured 2026-11-25), and the first screen
#: needs none of it. ``_preload`` loads them in a thread once the screen is up.
_CATALOG = "omnimarket.handlers.model_catalog"
_ROWS = "omnimarket.handlers.models_cli_output"
#: The sign-in node's commands (OMN-25070): /settings and the header call its
#: own functions, so the TUI and the CLI never differ.
_SIGN_IN = "omnimarket.nodes.node_onex_sign_in_effect.cli"
#: How the TUI signs a person in: a link and a code, with the browser opened.
_LOGIN_ARGV: tuple[str, ...] = ("login", "--code")
#: OMN-27629 AC15: the long-lived sign-in, made with a link and a code on any device.
_TOKEN_ARGV: tuple[str, ...] = ("login", "--create-token")
_LOCAL = "omnimarket.handlers.local_model_details"
#: The local settings database's adapter: the sentence it says when damaged.
_BYOK_STORE = "omnimarket.inference.local_byok_credential_adapter"
_SETTINGS_FILE = "omnimarket.handlers.local_settings_file"
#: The setup handler: where a failed test is recorded (the `t` key's own record).
_MODEL_SETUP = "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup"
#: What finds the model servers on this computer (OMN-26620 AC190).
_SERVERS = "omnimarket.nodes.node_model_setup_effect.handlers.local_server_search"


def _lazy(module: str) -> Any:
    """A module imported the first time it is needed."""
    return importlib.import_module(module)


def _preload() -> None:
    """Import the slow modules off the event loop, so the first tab never waits."""
    for module in (_CATALOG, _ROWS, _LOCAL, _SERVERS):
        _lazy(module)


def _list_for_window(provider: str, api_key: str) -> ModelByokModelListing:
    # Imported on first use, like _CATALOG, and checked against its own signature.
    from omnimarket.handlers.routing.byok_model_listing import list_byok_models

    return list_byok_models(provider, api_key)


def _list_and_remember_models(provider: str, api_key: str) -> ModelByokModelListing:
    listing: ModelByokModelListing = _lazy(_CATALOG).list_and_remember_models(
        provider, api_key
    )
    return listing


_PROMPTING_OPTIONS = frozenset(("interactive", "yes"))


def _shortcut_paths() -> dict[tuple[str, ...], str]:
    """The design file's shortcuts, in order: path -> one-line help."""
    return {s.path: s.help for s in tui_design().shortcuts}


#: The cells of the icon column, the space after the icon included: padded by
#: cell width, so a wide glyph never moves a name (OMN-26620 AC19).
_ICON_CELLS = 3


def _command_columns(entry: ModelTuiCommand) -> tuple[str, str, str]:
    """A command's icon, /name and hint, the first two padded to their columns."""
    design = tui_design()
    name = entry.path[0]
    glyph = icon(f"cmd_{name}")
    return (
        glyph + " " * max(_ICON_CELLS - cell_len(glyph), 1),
        f"/{' '.join(entry.path)}".ljust(design.palette.name_width),
        design.palette.hints.get(name, entry.help),
    )


def _palette_row(entry: ModelTuiCommand) -> Text:
    """One command as /help lists it: icon, /name, short hint."""
    glyph, name, hint = _command_columns(entry)
    row = Text(no_wrap=True, overflow="ellipsis")
    row.append(glyph, style=_style("primary"))
    row.append(name, style=_style("foreground", "bold"))
    row.append(hint, style=_style("muted"))
    return row


def _menu_row(
    entry: ModelTuiCommand, *, selected: bool, width: int, console: Console
) -> Text:
    """One row of the / menu, fitted to ``width``: the hint is cut with an
    ellipsis, or, on the selected row, wrapped under its own column. No colour
    here: the menu's stylesheet gives the row the theme's (OMN-26620 AC25)."""
    glyph, name, hint = _command_columns(entry)
    head = f"{prefix(selected)}{glyph}{name}"
    indent = cell_len(head)
    room = max(width - indent, 1)
    lines = [Text(hint)]
    if selected:
        wrapped = list(Text(hint).wrap(console, room))
        keep = tui_design().palette.selected_lines
        if len(wrapped) > keep:
            rest = Text(" ").join(wrapped[keep - 1 :])
            wrapped = [*wrapped[: keep - 1], rest]
        lines = wrapped
    row = Text(head, no_wrap=True)
    for at, line in enumerate(lines):
        line.rstrip()
        line.truncate(room, overflow="ellipsis")
        if at:
            row.append("\n" + " " * indent)
        row.append_text(line)
    return row


class _CommandMenu(RowBar, OptionList):
    """The / menu (OMN-26620 AC18, AC25): a row a command, the selected one tinted
    and alone wrapping, and under them how many more there are, never a scrollbar."""

    def __init__(self) -> None:
        super().__init__(id="palette", classes=SELECT)
        self._entries: list[ModelTuiCommand] = []
        #: The line under the rows, with the menu's lower edge.
        self.more = Static(id="palette-more")

    def fill(self, entries: list[ModelTuiCommand]) -> None:
        # Emptied first: clearing moves the highlight, which redraws by entry.
        self._entries = []
        self.clear_options()
        self._entries = entries
        self.add_options(
            Option(self._row(entry, False), id=" ".join(entry.path))
            for entry in entries
        )
        self.shown(bool(entries))
        if entries:
            self.highlighted = 0

    def shown(self, shown: bool) -> None:
        self.display = shown
        self.more.display = shown

    def _row(self, entry: ModelTuiCommand, selected: bool) -> Text:
        width = self.size.width or self.app.size.width
        return _menu_row(
            entry, selected=selected, width=width, console=self.app.console
        )

    def watch_highlighted(self, highlighted: int | None) -> None:
        super().watch_highlighted(highlighted)
        self._draw()

    def on_resize(self) -> None:
        self._draw()

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        self._count()

    def _draw(self) -> None:
        for at, entry in enumerate(self._entries):
            self.replace_option_prompt_at_index(
                at, self._row(entry, at == self.highlighted)
            )
        self._fit()

    def _row_heights(self) -> list[int]:
        """The lines each command takes."""
        return [
            str(self.get_option_at_index(at).prompt).count("\n") + 1
            for at in range(self.option_count)
        ]

    def _fit(self) -> None:
        """When the commands do not fit, one of the rows goes to the count."""
        rows = tui_design().palette.max_rows
        overflow = sum(self._row_heights()) > rows
        self.styles.max_height = rows - (1 if overflow else 0)
        self.more.styles.height = 1
        self.call_after_refresh(self._follow)

    def _follow(self) -> None:
        self.scroll_to_highlight()
        self._count()

    def _count(self) -> None:
        rows = tui_design().palette.max_rows
        heights = self._row_heights()
        words = ""
        if sum(heights) > rows:
            end = int(self.scroll_offset.y) + rows - 1
            below = sum(sum(heights[:at]) >= end for at in range(len(heights)))
            if below:
                words = tui_design().palette.more.format(count=below)
        self.more.update(Text(prefix(False) + words if words else ""))


#: The widest line of /help's keys: narrower than any window onex is laid
#: out for, so the line never wraps.
_HELP_KEYS_WIDTH = 44


def help_renderable(entries: Iterable[ModelTuiCommand]) -> Text:
    """/help: one sentence, each command as the / menu shows it, then the
    keys, bold, with their words muted (mockups v2, page 10)."""
    design = tui_design()
    lines = [Text(design.help, style=_style("foreground")), Text()]
    lines += [_palette_row(entry) for entry in entries]
    # The pairs are packed into short lines, so a line never breaks inside
    # one (H2: Rich breaks even at a no-break space).
    rows: list[Text] = [Text()]
    separator = design.words["hint_separator"]
    for pair in design.words["help_keys"].split(separator):
        key, _, word = pair.partition(" ")
        row = rows[-1]
        if row and row.cell_len + len(pair) + 3 > _HELP_KEYS_WIDTH:
            row = Text()
            rows.append(row)
        if row:
            row.append(separator, style=_style("muted"))
        row.append(key, style=_style("foreground", "bold"))
        row.append(f" {word}", style=_style("muted"))
    lines += [Text(), *rows]
    return Text("\n").join(lines)


def _is_customer_command(path: tuple[str, ...]) -> bool:
    """Whether ``path`` is one of the customer commands or a subcommand of one.

    `/delegation on` runs because `delegation` is a customer command.
    """
    return any(path[: len(command)] == command for command in _customer_heads())


def _customer_heads() -> tuple[tuple[str, ...], ...]:
    """The customer commands and the typed aliases of them (operator ruling
    2026-12-06: /config and /model are the commands, with no other name)."""
    design = tui_design()
    named = tuple(
        (alias,)
        for alias, target in design.aliases.items()
        if (target,) in design.customer_commands
    )
    return (*design.customer_commands, *named)


def _alias_paths() -> set[tuple[str, ...]]:
    """Typed-only names (an alias) never listed in the palette."""
    return {(alias,) for alias in tui_design().aliases}


def _quits(text: str) -> bool:
    """ "exit" or "quit" typed alone, no slash: the user means to leave, not
    to send the word to a model (end-to-end pass 2026-11-26)."""
    words = {"quit"} | {
        alias for alias, target in tui_design().aliases.items() if target == "quit"
    }
    return text.lower() in words


_LOG = logging.getLogger(__name__)

#: Crash text a page never shows (OMN-26620 AC9; A23 f3 item 7).
_BROKEN_OUTPUT = re.compile(
    r"^(Traceback \(most recent call last\)|\w*(Error|Exception)\b)|\[Errno \d+\]",
    re.MULTILINE,
)


def _shows_as_lines(raw_output: str, code: int) -> bool:
    """Output that is not the /doctor page but ran fine shows as it is (A23 f12);
    a failed run or crash text gets the plain message instead."""
    return (
        code == 0 and bool(raw_output.strip()) and not _BROKEN_OUTPUT.search(raw_output)
    )


def _picker() -> tuple[ModelSetupPickerProvider, ...]:
    """What /config offers: declared providers followed by listed providers."""
    traits = setup_provider_traits()
    return tuple(
        p for p in traits.picker_providers() if provider_turned_off(p.provider) is None
    )


def _usd(amount: float) -> str:
    """A price per 1M tokens: two places, more only for a fraction of a cent."""
    return f"${amount:.2f}" if amount >= 0.01 or amount == 0 else f"${amount:.4f}"


def _key_host(provider: str) -> str | None:
    """The one host ``provider``'s key is sent to: its endpoint as onex's own
    backend table writes it from the provider's docs, never a third-party list."""
    from omnimarket.handlers.routing.byok_provider_backends import (
        resolve_byok_provider_backend,
    )

    with contextlib.suppress(Exception):  # a provider with no fixed address
        row = resolve_byok_provider_backend(provider)
        if row is not None and row.endpoint_url:
            return urlparse(row.endpoint_url).hostname
    return None


def _offered() -> tuple[ModelSetupPickerProvider, ...]:
    """What /config offers to add: the same list ``onex models add`` takes (OMN-27629 AC16)."""
    return setup_provider_traits().offered()


def _entry(provider: str) -> ModelSetupPickerProvider | None:
    return next((e for e in _picker() if e.provider == provider), None)


def _catalogue_labels() -> dict[str, str]:
    """The catalogue's name for every provider it names (loaded on use)."""
    labels: dict[str, str] = _lazy(
        "omnimarket.handlers.model_provider_labels"
    ).MODEL_LABELS
    return labels


def _label(provider: str) -> str:
    # OMN-26620 Amendment 23, item 19: a provider with no picker row (one added by
    # URL, "openai_compatible") shows the catalogue's name, never its raw id.
    entry = _entry(provider)
    return entry.label if entry else _catalogue_labels().get(provider, provider)


def _provider_labels(choices: Iterable[ModelSetupPickerProvider]) -> dict[str, str]:
    """Provider id to name for the models table: the catalogue's, then the picker's."""
    return {**_catalogue_labels(), **{e.provider: e.label for e in choices}}


def _listing_problem(listing: Any, provider: str) -> str | None:
    """The sentence for a key test that ended without a list, or None when it listed.

    OMN-26620 Amendment 23, item 5: each outcome has its own words, so a customer
    whose account has no credit is not told to try again when the provider is
    reachable. The provider's own text is never used.
    """
    outcome = listing.outcome
    if outcome == "listed":
        return None
    label = _label(provider)
    if outcome == "rejected":
        return _say("add_bad_key", provider=label)
    word = {
        "billing": "add_no_credit",
        "unsupported": "add_unsupported",
        "refused": {
            "moderation": "add_moderation",
            "subscription": "add_subscription",
            "suspended": "add_suspended",
        }.get(listing.refusal or "", "add_account_refused"),
    }.get(outcome, "add_unreachable")
    return _say(word, provider=label)


def _row_label(provider: str, server: str | None = None) -> str:
    """The provider's label, and the server's name when the server said it."""
    if not server:
        return _label(provider)
    return tui_design().model_table.server_label.format(
        provider=_label(provider), server=server
    )


def _say(name: str, **parts: object) -> str:
    """A model screen's sentence from tui_design.yaml, its parts filled in."""
    return shell_say(name, **parts)


#: What OnexTui.run returns when the person chose Restart now after /update;
#: tui_command then starts the updated onex in its place (OMN-25070 AC33).
#: An int, as the app's other exit value (0) is; no other exit uses it.
RESTART = 75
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


def _update_check_record() -> Path:
    return Path.home() / ".onex" / "update_check.json"


def _update_checked_today() -> bool:
    """Whether the index was read for an update in the last day."""
    try:
        data = json.loads(_update_check_record().read_text(encoding="utf-8"))
        return time.time() - float(data["checked_at"]) < _UPDATE_CHECK_SECONDS
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _note_update_check() -> None:
    record = _update_check_record()
    with contextlib.suppress(OSError):
        record.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        record.write_text(json.dumps({"checked_at": time.time()}) + "\n")


def _on_server(model: str, url: str | None) -> str:
    """A model, with the server it runs on when it was added by URL (OMN-23413)."""
    if not url:
        return model
    return _say("model_on_server", model=model, server=urlparse(url).netloc or url)


def _first_text(provider: str, model: str, url: str | None) -> str:
    """The model tried first, its server and its provider."""
    return _say("first_model", model=_on_server(model, url), provider=_label(provider))


def _hint(provider: str) -> str:
    entry = _entry(provider)
    return entry.hint if entry else ""


def _hosted(provider: str) -> bool:
    return not setup_provider_traits().needs_url(provider)


def _address_or_key(value: str) -> str:
    """What the add window returns: the address of an address-and-key pair."""
    return value.partition("\n")[0]


def _keyed_server(provider: str) -> bool:
    """An address and a key both asked (OpenAI-compatible, operator 2026-12-17)."""
    traits = setup_provider_traits()
    return traits.needs_url(provider) and traits.needs_key(provider)


class ModelTuiCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: tuple[str, ...]
    help: str
    needs_terminal: bool

    @property
    def label(self) -> str:
        return "/" + " ".join(self.path)


#: The command groups whose palette commands change what the status bar shows,
#: so it is read again after them (review 2026-11-15: `/delegation on` left
#: the bar and the next /delegation tab on the state from before).
_STATE_GROUPS: tuple[tuple[str, ...], ...] = (("models",), ("delegation",), ("hooks",))
#: Of those, the ones that switch delegation: its state is unread until then.
_SWITCH_GROUPS: tuple[tuple[str, ...], ...] = (("delegation",), ("hooks",))


# ModelTuiStatus lives in models/model_tui_status.py (CodeQL cyclic import).
def _header_account(status: ModelTuiStatus) -> str | None:
    """Who is signed in, by name: the email before its @; the signed-out words, or nothing unread."""
    if status.signed_in is None:
        return None
    if status.signed_in and status.account:
        return status.account.partition("@")[0] or status.account
    return _say("header_signed_out")


#: The status read's profile for a developer's own plugin (OMN-26620).
PROFILE_DEVELOPER = "developer"


def _delegation_state(hook: str | None) -> DelegationState:
    """The state `onex delegation status` reports: a failed read is neither on
    nor off (review 2026-11-15: drawn as OFF, an untouched Save switched off)."""
    if hook == STATE_ON:
        return "hook"
    return STATE_OFF if hook == STATE_OFF else "unknown"


def _delegation_read(
    code: int, text: str
) -> tuple[DelegationState, dict[str, str], str | None]:
    """(state, hooks, why it failed) from `onex delegation status --json` output.

    A non-zero exit, no status line or an unknown status is "unknown", never off.
    """
    document = _last_json_object(text)
    status = document.get("status") if document is not None else None
    state = _delegation_state(status if isinstance(status, str) else None)
    # A missing Claude Code is said whatever the status is.
    missing: dict[str, str] = (
        {"claude_code": "not_installed"}
        if claude_code_state(document)[0] == "not_installed"
        else {}
    )
    if code or document is None or state == "unknown":
        why = _say("exit_code", code=code) if code else _say("status_no_line")
        return ("unknown", missing, f"{why}: {_last_line(text, '')}")
    hooks = _with_switches(_hook_presence(document), document)
    for part, allowed in (
        ("skill", ("enabled", "disabled", "not_installed", "unknown")),
        ("profile", ("developer", "customer")),
        ("plugin", (STATE_ON, STATE_OFF, "unknown")),
    ):
        value = document.get(part)
        if isinstance(value, str) and value in allowed:
            hooks[part] = value
    if document.get("repair") == "needed":
        switches = document.get("switches")
        paused = isinstance(switches, dict) and switches.get("prompts") == "paused"
        hooks["repair"] = "paused" if paused else "needed"
    return state, {**hooks, **missing}, None


def _with_switches(
    hooks: dict[str, str], document: dict[str, object]
) -> dict[str, str]:
    """An installed hook whose own switch is off reads "paused" (status's
    "switches", operator 2026-11-15: "build separate switches")."""
    switches = document.get("switches")
    if not isinstance(switches, dict):
        return hooks
    merged = dict(hooks)
    for hook in tui_design().delegation.hooks:
        if (
            switches.get(hook.switch) == "paused"
            and merged.get(hook.key) == "installed"
        ):
            merged[hook.key] = "paused"
    return merged


def _count(n: int, noun: str) -> str:
    """``1 model``, ``2 models``."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


class ModelTuiSetupChoice(BaseModel):
    """One provider and the models chosen for it; the key never reaches argv or the log."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    url: str | None
    models: tuple[str, ...]
    key: SecretStr | None = None

    def models_argv(self, stored: tuple[str, ...] = ()) -> tuple[str, ...]:
        """The one `onex models add` that stores these models (OMN-23413).

        A server with no key (a local server) appends them after the models
        already declared there. A key is stored with its whole ordered list,
        so the models it already has (``stored``) come first and none is
        dropped. The key itself goes on stdin, never into argv.
        """
        traits = setup_provider_traits()
        if self.url and self.key is None and traits.needs_url(self.provider):
            owner = traits.registration(self.provider, keyed=False)
            every = tuple(part for m in self.models for part in ("--model", m))
            return ("models", "add", owner, "--url", self.url, *every)
        if self.key is None:
            extra = tuple(part for m in self.models for part in ("--model", m))
            return ("models", "add-model", self.provider, *extra)
        wanted = tuple(dict.fromkeys((*stored, *self.models)))
        every = tuple(part for m in wanted for part in ("--model", m))
        if self.url and traits.needs_url(self.provider):  # OpenAI-compatible
            return ("models", "add", self.provider, "--url", self.url, *every)
        return ("models", "add", self.provider, *every)


class ProtocolTuiRunner(Protocol):
    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int: ...

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]: ...

    def in_terminal(self, argv: tuple[str, ...]) -> int: ...


_CORE_SURFACE_SWITCH = "ONEX_CLI_SHOW_ALL_COMMANDS"


def _needs_terminal(command: click.Command) -> bool:
    """A command that can prompt runs in the real terminal, not the output pane."""
    for param in command.params:
        if isinstance(param, click.Option) and (
            param.prompt or param.hide_input or param.name in _PROMPTING_OPTIONS
        ):
            return True
    return False


def command_tree(
    root: click.Group, keep: Callable[[tuple[str, ...]], bool] | None = None
) -> tuple[ModelTuiCommand, ...]:
    """Every leaf command under ``root``, read from click at call time.

    ``keep`` decides from a command's path alone, before it is loaded: an onex
    extension is imported when it is loaded, and some take seconds (OMN-26688).
    """
    found: list[ModelTuiCommand] = []

    def walk(group: click.Group, ctx: click.Context, prefix: tuple[str, ...]) -> None:
        for name in group.list_commands(ctx):
            if keep is not None and not keep((*prefix, name)):
                continue
            try:
                command = group.get_command(ctx, name)
            except Exception:  # an extension that fails to load is left out, not fatal
                continue
            if command is None or command.hidden:
                continue
            path = (*prefix, name)
            if isinstance(command, click.Group):
                walk(command, click.Context(command, parent=ctx, info_name=name), path)
                if not command.invoke_without_command:
                    continue
            found.append(
                ModelTuiCommand(
                    path=path,
                    help=command.get_short_help_str(limit=72),
                    needs_terminal=_needs_terminal(command),
                )
            )

    # The locked core lists and resolves a group it classes INTERNAL (config,
    # delegation, models) only with this switch on, and /config and /delegation
    # are customer commands here. What the TUI lists and runs is the customer
    # list in tui_design.yaml, so it reads the whole tree and filters itself.
    previous = os.environ.get(_CORE_SURFACE_SWITCH)
    os.environ[_CORE_SURFACE_SWITCH] = "1"
    try:
        walk(root, click.Context(root, info_name=PROGRAM), ())
    finally:
        if previous is None:
            os.environ.pop(_CORE_SURFACE_SWITCH, None)
        else:
            os.environ[_CORE_SURFACE_SWITCH] = previous
    return tuple(sorted(found, key=lambda entry: entry.path))


def _runnable(path: tuple[str, ...]) -> bool:
    """Whether the prompt can run ``path``, or a command under it."""
    design = tui_design()
    if design.replaces(path):
        return False
    return any(
        path[: len(cmd)] == cmd or cmd[: len(path)] == path for cmd in _customer_heads()
    )


def _last_json_object(text: str) -> dict[str, object] | None:
    """The delegate result: the last line of stdout that parses as an object."""
    for line in reversed(text.splitlines()):
        if line.lstrip().startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    return None


def _find_attempts(value: object, depth: int = 0) -> list[dict[str, object]]:
    """The receipt's attempts, wherever the command's JSON nests them."""
    if depth > 6:
        return []
    if isinstance(value, dict):
        found = value.get("attempts")
        if isinstance(found, list) and all(isinstance(a, dict) for a in found):
            return [a for a in found if isinstance(a, dict)]
        for inner in value.values():
            hit = _find_attempts(inner, depth + 1)
            if hit:
                return hit
    return []


def _onex_message(out: str, err: str) -> str:
    """What onex said in a refused ``--json`` run: its own ``message``, never the
    JSON line (T3-F1). Text that is not JSON is read as it was."""
    for text in (out, err):
        document = _last_json_object(text)
        if document is not None:
            return str(document.get("message") or "")
    return err or out


def _failure_reason(document: dict[str, object]) -> str | None:
    result = document.get("result")
    if not isinstance(result, dict):
        return None
    for source in (result, result.get("terminal_payload")):
        if isinstance(source, dict):
            for key in ("terminal_failure_reason", "error_message"):
                if source.get(key):
                    return str(source[key])
    return None


def _status_timeout() -> float:
    """How long the status read may take before the bar says it could not read."""
    return tui_design().status_read_seconds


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


def signed_in_account() -> str | None:
    """The signed-in email, read from ``~/.onex`` by the sign-in node (no network).

    An unreadable sign-in counts as signed out, so /dashboard stays shut.
    """
    try:
        return cast("str | None", _lazy(_SIGN_IN).signed_in_account())
    except Exception:  # the status bar never crashes on a sign-in read
        _LOG.warning("the sign-in could not be read", exc_info=True)
        return None


def stay_signed_in_offered() -> bool:
    """Whether to offer the long-lived sign-in: a short one is stored and the contract offers it (AC15)."""
    try:
        return bool(_lazy(_SIGN_IN).stay_signed_in_offered())
    except Exception:  # an unreadable sign-in gets no offer, never a crash
        _LOG.warning("the sign-in could not be read", exc_info=True)
        return False


def sign_in_ended() -> bool:
    """Whether a short sign-in ended after a break and nobody signed in since (OMN-27629 AC15)."""
    try:
        return bool(_lazy(_SIGN_IN).sign_in_ended())
    except Exception:  # unreadable: say the usual line
        _LOG.warning("the sign-in could not be read", exc_info=True)
        return False


def sign_in_required() -> bool:
    """Whether this install asks for a sign-in; the sign-in node decides."""
    try:
        return bool(_lazy(_SIGN_IN).sign_in_required())
    except Exception:  # the rule cannot be read: ask for a sign-in, never skip it
        _LOG.warning("the sign-in rule could not be read", exc_info=True)
        return True


def signed_in_name() -> str | None:
    """The signed-in name, read from ``~/.onex`` by the sign-in node (no network).

    An unreadable sign-in counts as signed out, so /dashboard stays shut.
    """
    try:
        return cast("str | None", _lazy(_SIGN_IN).signed_in_name())
    except Exception:  # the status bar never crashes on a sign-in read
        _LOG.warning("the sign-in could not be read", exc_info=True)
        return None


def settings_view(
    environment: str | None, say: Callable[[str], None]
) -> dict[str, object]:
    """`onex settings`, the sign-in node's own function: the account, environment
    and addresses, after switching to ``environment`` when one is given."""
    return cast(
        "dict[str, object]",
        _lazy(_SIGN_IN).settings_view(new_environment=environment, say=say),
    )


#: claude-hooks step outcomes that mean the hook is not in Claude Code.
_HOOK_ABSENT = frozenset({"action_required", "unavailable"})


def _hook_presence(doc: object) -> dict[str, str]:
    """prompt_hook from status's claude-hooks evidence (OMN-23413: one hook)."""
    observations = doc.get("observations") if isinstance(doc, dict) else None
    for observation in observations if isinstance(observations, list) else ():
        evidence = (
            observation.get("evidence") if isinstance(observation, dict) else None
        )
        if isinstance(evidence, dict) and observation.get("step") == "claude-hooks":
            found = {
                key: str(evidence[key]) for key in ("prompt_hook",) if key in evidence
            }
            # No evidence, and the step says the hook must be installed or
            # repaired (the plugin is absent): Claude Code does not have it.
            if not found and observation.get("status") in _HOOK_ABSENT:
                found = {"prompt_hook": "missing"}
            return found
    return {}


#: The longest a held key waits: a command that has not answered by then
#: lets the keys typed after it through.
_HOLD_SECONDS = 1.0


def metering_never_used(text: str) -> bool:
    """Whether `onex metering` refused because nothing was ever delegated
    here: no evidence store exists yet. That is no usage, not a fault; any
    other refusal still says the read failed."""
    # OMN-26620 amendment 25: the command says its plain sentence, not the database path.
    return _say("metering_store_missing") in text


#: No run costs, takes or counts more; past it the arithmetic overflows.
_LARGEST = 1e15
# Unicode's names for the characters that override or isolate text direction.
_DIRECTION_CLASSES = frozenset(
    ("LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI")
)


def _printable(text: str) -> str:
    """``text`` without the control characters that could drive the terminal, or
    the direction overrides that could show it in another order."""
    return "".join(
        c
        for c in text
        if c in "\n\t"
        or (
            unicodedata.category(c) != "Cc"
            and unicodedata.bidirectional(c) not in _DIRECTION_CLASSES
        )
    )


def _finite(value: object) -> float | None:
    """A backend's number, or None: a bool, NaN, infinity or one too large to be
    a cost, a time or a count is not one."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if abs(value) <= _LARGEST else None  # false for NaN


def _whole(value: object) -> int | None:
    """A backend's count, or None when it is not a number of things."""
    number = _finite(value)
    return int(number) if number is not None and number >= 0 else None


def _measured_cost(metrics: dict[str, object]) -> float | None:
    """The run's cost in USD, or None when it was not measured: no cost_usd, or a
    zero the backend marks cost_measured false, which means unknown, not free."""
    value = _finite(metrics.get("cost_usd"))
    if value is None or value < 0:
        return None
    if not value and metrics.get("cost_measured") is False:
        return None
    return value


def _last_line(out: str, err: str) -> str:
    lines = [ln for ln in (err or out).strip().splitlines() if ln.strip()]
    return lines[-1] if lines else "no output"


def _delegation_absent(fix: str | None) -> bool:
    """Whether the delegation status said this onex carries no delegation files."""
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
        DELEGATION_NOT_IN_THIS_VERSION,
    )

    return fix == DELEGATION_NOT_IN_THIS_VERSION


#: Claude Code is installed but not usable until the user acts (OMN-27475): never
#: signed in, a sign-in that has to be redone, a keychain that cannot save one.
_SIGN_IN_STATES = ("signed_out", "sign_in_needed", "keychain_locked")

#: While one of them shows, the line re-reads Claude Code this often, so a
#: sign-in finished elsewhere shows here without leaving the tab (OMN-27475).
_CLAUDE_RECHECK_S = 3.0


def claude_code_state(document: dict[str, object] | None) -> tuple[str, str]:
    """(state, fix) from `onex delegation status --json`: not_installed,
    signed_out, ready, installed, or unknown (OMN-23413). The CLI's top-level
    claude_code is used when it names a state (audit S9-14); an older document
    without it is read from the claude-plugin step."""
    if document is None:
        return ("unknown", "")
    named = document.get("claude_code")
    if named in ("not_installed", *_SIGN_IN_STATES, "ready", "installed"):
        return (str(named), str(document.get("fix") or ""))
    steps = document.get("observations")
    step = next(
        (
            o
            for o in (steps if isinstance(steps, list) else [])
            if isinstance(o, dict) and o.get("step") == "claude-plugin"
        ),
        None,
    )
    if step is None:
        return ("unknown", "")
    fix = str(step.get("fix") or "")
    marked = (step.get("evidence") or {}).get("claude_code")
    if marked in ("not_installed", *_SIGN_IN_STATES):
        return (str(marked), fix)
    if step.get("status") == "success":
        return ("ready", "")
    return ("installed", fix)


def _stopped_by(out: str, err: str) -> str:
    """The one step that stopped a setup run, with its fix, else the last line."""
    if _SETUP_LOCK in out or _SETUP_LOCK in err:  # say what to do, not the error
        return _say("setup_busy")
    for document in reversed(_json_rows(out)):
        steps = document.get("observations")
        for step in steps if isinstance(steps, list) else ():
            if isinstance(step, dict) and step.get("status") not in (
                "success",
                "skipped",
                None,
            ):
                fix = str(step.get("fix") or "").split(". The ")[0]
                return _say(
                    "step_fix",
                    step=step.get("step"),
                    fix=fix or step.get("status"),
                )
    return _last_line(out, err)


def _delegation_fix(out: str, err: str, *, on: bool) -> str:
    """Why `onex delegation on|off --json` failed, in the command's own words:
    its top-level fix, and for off the claude-hooks step's, which names a
    refused hook removal (review 2026-11-15: the first failing setup step's fix
    sent the user to `onex setup`, which the TUI does not offer)."""
    if _SETUP_LOCK in out or _SETUP_LOCK in err:
        return _say("setup_busy")
    # Screen review R1-03 (2026-12-06): the command's own output never
    # reaches the page, nor a word for its internals (operator 2026-12-06):
    # one plain sentence with its next step instead.
    plain = _say("delegation_not_on" if on else "delegation_not_off")
    document = _last_json_object(out)
    if document is None:
        return plain
    fix = document.get("fix")
    if "skill" in document and isinstance(fix, str):
        if fix.endswith("Run onex delegation on."):
            return _say("delegation_repair")
        return plain if _INTERNAL_WORDS.search(fix) else fix
    steps = document.get("observations")
    hooks = next(
        (
            step
            for step in (steps if isinstance(steps, list) else ())
            if isinstance(step, dict)
            and step.get("step") == "claude-hooks"
            and step.get("status") not in ("success", None)
            and step.get("fix")
        ),
        None,
    )
    if not on and hooks is not None:
        fix = hooks["fix"]
    said = str(fix) if fix else ""
    return plain if not said or _INTERNAL_WORDS.search(said) else said


#: Both setup lock refusals (setup run, and setup or plugin change) contain it.
_SETUP_LOCK = "holds the setup lock"

# The CLI's failure text leads with how delegation routed ("returned_to_caller:
# quality_veto; no model you chose finished the task; ..."), and the cause comes
# last, often after the first 160 characters. These drop that framing.
_LAST_ERROR = "last error:"
_PINNED = re.compile(r"^pinned_backend_failed: .*? does not move to another backend: ")
_TAG = re.compile(r"^(?:[A-Z][A-Z_]+|[a-z]+(?:_[a-z]+)+): ")
_TICKET_NOTE = re.compile(r"\s*\(OMN-\d+[^)]*\)?\s*$")
_FRAMING = ("returned_to_caller", "no model you chose", "do the task in this session")


def plain_reason(raw: str, limit: int) -> str:
    """The cause in a CLI failure, without its routing framing, cut at a word."""
    text = " ".join(raw.split())
    if _LAST_ERROR in text:
        text = text.rsplit(_LAST_ERROR, 1)[1].strip()
    text = _PINNED.sub("", text.removeprefix("Error: "))
    kept: list[str] = []
    for clause in text.split("; "):
        while _TAG.match(clause):
            clause = _TAG.sub("", clause, count=1)
        clause = clause.rsplit(" -- ", 1)[-1]
        if " " not in clause.strip() or any(f in clause for f in _FRAMING):
            continue
        kept.append(clause.strip())
    text = _TICKET_NOTE.sub("", "; ".join(kept))
    if text.count("(") > text.count(")"):
        text += ")"
    cut = text.endswith("...")
    if cut:
        text = text[:-3].rsplit(" ", 1)[0]
    if len(text) > limit:
        text, cut = text[: limit - 1].rsplit(" ", 1)[0], True
    return text + tui_design().drawing.ellipsis if cut and text else text


def _not_saved(
    argv: tuple[str, ...], rows: Sequence[Mapping[str, object]]
) -> str | None:
    """AC52: the line for a ``models add`` that saved nothing, else ``None``."""
    if argv[:2] != ("models", "add"):
        return None
    row = next((r for r in rows if r.get("status") == "failed"), None)
    if row is None:
        return None
    raw = " ".join(str(row.get("reason") or "").split())
    provider = str(row.get("provider") or (argv[2:3] and argv[2]) or "")
    endpoint = row.get("endpoint")
    # Loaded on use: the module pulls in the inference stack (fast start).
    local = (
        provider
        == _lazy(
            "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup"
        ).LOCAL_URL_PROVIDER
    )
    labels = _lazy("omnimarket.handlers.model_provider_labels").MODEL_LABELS
    reason = plain_failure(
        raw,
        label=labels.get(provider, provider or "the provider"),
        local=local,
        endpoint=str(endpoint) if endpoint else None,
        app=True,
    )
    if reason == raw:  # not delegation's own words: shorten it as any reason
        reason = plain_reason(raw, tui_design().reason_chars) or "failed"
    return _say("model_not_saved", model=str(row.get("model")), reason=reason)


def _test_reason(provider: str, reason: str) -> str:
    """A failed model test's reason in onex's words; the provider's own text stays
    in the log (T3-F2), as ``_not_saved`` does for a model that was not saved."""
    raw = " ".join(reason.split())
    if not raw:
        return ""
    _LOG.warning("model test: %s", raw)
    local = provider == _lazy(_MODEL_SETUP).LOCAL_URL_PROVIDER
    said = plain_failure(raw, label=provider, local=local, app=True)
    if said == raw:  # not delegation's own words: shorten it as any reason
        said = plain_reason(raw, tui_design().reason_chars)
    return said


def _tested_line(provider: str, result: Mapping[str, object]) -> Text:
    """One model's test result as one line: ready, busy, or stored but failing."""
    glyphs = tui_design().glyphs
    model = str(result.get("model"))
    status = result.get("status")
    if status == "passed":
        return Text(
            f"{glyphs.done} " + _say("model_ready", model=model, provider=provider),
            style=_style("success"),
        )
    short = _test_reason(provider, str(result.get("reason") or "")) or str(status)
    if status == "throttled":
        return Text(
            f"{glyphs.unchanged} " + _say("model_busy", model=model, reason=short),
            style=_style("warning"),
        )
    return Text(
        f"{glyphs.failed} " + _say("model_test_failed", model=model, reason=short),
        style=_style("error"),
    )


def _discovered_models(text: str) -> tuple[str | None, list[str]]:
    """`models discover --json`: (message when nothing was found, model ids)."""
    document = _last_json_object(text) or {}
    models = document.get("models")
    found = [str(m) for m in models] if isinstance(models, list) else []
    message = document.get("message")
    return (None if found else str(message or _say("none_found"))), found


type TestedCatalog = ModelByokModelListing | tuple[str, ...]


def _step_rail(provider: str, passed: bool = False) -> str:
    rail = (
        "add_rail"
        if _hosted(provider)
        else "add_address_key_rail"
        if _keyed_server(provider)
        else "add_address_rail"
    )
    return _say(rail + "_done" if passed else rail)


type ListModels = Callable[[str, str], ModelByokModelListing]
#: Reads the models.dev index (cached under the ONEX home); tests pass a fixture.
type LoadIndex = Callable[[], ModelsDevIndex]
#: Reads the key saved for a provider; tests pass a fixture.
type StoredKey = Callable[[str], SecretStr | None]

#: Stands in for a saved key in what a model list depends on: the key itself
#: is read only when the list is fetched, and never kept on the screen.
_SAVED_KEY = "\x00saved"


def _stored_key(provider: str) -> SecretStr | None:
    """The key saved for ``provider``, read without writing; None if unreadable."""
    from omnimarket.nodes.node_onex_setup_effect.cli_choices import stored_key

    return stored_key(provider)


def _default_index() -> ModelsDevIndex:
    """Nothing from models.dev: a model's context and price are what its
    provider's own API says, or unknown (operator 2026-11-26: "don't use
    models.dev or any otehr things just use offcial docs")."""
    return cast("ModelsDevIndex", _lazy(_CATALOG).EMPTY_INDEX)


#: Asks the server at a base URL about its models; tests pass a fixture.
ReadServer = Callable[[str, tuple[str, ...]], dict[str, ModelLocalServerDetails]]


def _default_read_server(
    base: str, models: tuple[str, ...]
) -> dict[str, ModelLocalServerDetails]:
    return cast(
        "dict[str, ModelLocalServerDetails]",
        _lazy(_LOCAL).read_local_details(base, models),
    )


def _safe_server(
    read: ReadServer, base: str, models: tuple[str, ...]
) -> dict[str, ModelLocalServerDetails]:
    """Supplemental only: a server that does not answer leaves its details unknown."""
    try:
        return read(base, models)
    except Exception:  # the stored list still shows without it
        return {}


def _safe_index(load: LoadIndex) -> ModelsDevIndex:
    """Supplemental only: any failure leaves every enriched field unknown."""
    try:
        return load()
    except Exception:  # the provider's own list still shows without it
        return cast("ModelsDevIndex", _lazy(_CATALOG).EMPTY_INDEX)


def _listed_entry(
    provider: str, model: ModelByokListedModel, index: ModelsDevIndex
) -> ModelCatalogEntry:
    """A hosted provider's model: the provider's own context and price first."""
    return cast(
        "ModelCatalogEntry",
        _lazy(_CATALOG).listed_catalog_entry(
            provider, model, index, provider_label=_label(provider)
        ),
    )


def _server_entry(
    provider: str,
    model_id: str,
    index: ModelsDevIndex,
    said: ModelLocalServerDetails | None = None,
) -> ModelCatalogEntry:
    """A model a user-run server listed: local, so no API price applies; what the
    server itself said names it and states its context and capabilities."""
    entry: ModelCatalogEntry = _lazy(_CATALOG).catalog_entry(
        provider,
        model_id,
        deployment="local",
        index=index,
        provider_label=_row_label(provider, said.server if said else None),
        context_tokens=said.context_tokens if said else None,
        capabilities=said.capabilities if said else None,
    )
    return entry


_ResultT = TypeVar("_ResultT")


#: How often the Docker tab reads the daemon and the stack again by itself.
_DOCKER_POLL_S = 5.0


def _now() -> float:
    """The clock of the undo window, its own so a test can move it alone."""
    return time.monotonic()


def _notify_after_seconds() -> float:
    return tui_design().feedback.notify_after_seconds


def _slow_job(
    screen: Screen[Any],
    label: str,
    spot: Callable[[], Static | None],
    *,
    chip: bool = True,
    stoppable: bool = False,
) -> SlowJob:
    """The spinner and job chip of what runs on ``screen`` from now (AC27).
    ``chip=False`` when the spot's own words already say what it waits on;
    ``stoppable`` when Esc stops it, which its chip then says (OMN-26611 AC2)."""
    design = tui_design()
    words = _say(label)
    if stoppable:
        words = _say("job_stoppable", job=words)
    return SlowJob(
        screen,
        words,
        spot=spot,
        frames=_spinner_frames(),
        frame_seconds=design.activity.frame_seconds,
        after=design.feedback.slow_seconds,
        chip=chip,
    )


def _tab_hint(name: str) -> Text:
    """A tab's one footer line: each part's first word is its key, in bold."""
    return _hint_text(_say(name))


def _hint_text(sentence: str) -> Text:
    text = Text(no_wrap=True, overflow="ellipsis")
    separator = _say("hint_separator")
    for position, part in enumerate(sentence.split(separator)):
        key, _, action = part.partition(" ")
        if position:
            text.append(separator, style=_style("muted"))
        text.append(key, style=_style("foreground", "bold"))
        if action:
            text.append(f" {action}", style=_style("muted"))
    return text


def _summary(selection: ModelTuiSelection) -> Static:
    """The one line under the tabs, as the widget each tab shows it in."""
    return Static(_summary_text(selection), id="summary", classes="summary")


def _summary_text(selection: ModelTuiSelection) -> Text:
    """The one line under the tabs: how many models, on how many servers, the first."""
    servers = len({e.server_url for e in selection.entries if e.server_url})
    first = (
        _say(
            "summary_first",
            model=_on_server(selection.first[1], selection.first_url),
        )
        if selection.first
        else _say("summary_auto")
    )
    line = _say(
        "summary" if servers else "summary_no_servers",
        dot=tui_design().model_table.status_pill,
        models=_count(len(selection.entries), "model"),
        servers=_count(servers, "server"),
        first=first,
    )
    return Text(line, style=_style("secondary", "bold"))


def _base(url: str) -> str:
    """A server URL as the CLI stores it: no trailing ``/`` or ``/v1``."""
    return url.strip().rstrip("/").removesuffix("/v1")


async def _load_usage() -> ModelTuiUsage:
    """What this machine has measured, read off the event loop."""
    record = user_config_path().parent / "dashboard.json"

    def read() -> ModelTuiUsage:
        # Imported in the thread: the reader loads the inference stack, which
        # neither the first frame nor a typed key may wait for (OMN-26688).
        from omnimarket.nodes.node_onex_setup_effect.cli_usage import read_usage

        return read_usage(dashboard_record=record)

    return await asyncio.to_thread(read)


def mount_shell(screen: Screen[Any], current: str) -> None:
    """Dock the D+ tab row and page title on ``screen`` (OMN-26620 AC22)."""
    app = screen.app
    if not isinstance(app, OnexTui):
        return
    screen.add_class("-shelled")
    screen.mount(
        PageHead(
            _page_title(current),
            tui_design().words.get(f"about_{current}", ""),
            app.summary_parts,
        ),
        HintLine(_tab_hint(_hint_key(screen, current))),
        TabBar(
            getattr(screen, "SHELL_TAB", "") or current,
            app.account_words,
            app.open_section,
        ),
        before=0,  # the last is drawn on top
    )
    app.read_sections()
    # A page that shows measured numbers reads them; any page does once, for
    # the title row's tasks today.
    if hasattr(screen, "usage_read") or not app.usage_was_read:
        app.read_usage_again()


def _hint_key(screen: Screen[Any], current: str) -> str:
    if isinstance(screen, _TabbedScreen):
        return screen.hint_key()
    return f"hint_{current}"


def _page_title(current: str) -> str:
    words = tui_design().words
    return (
        words.get(f"page_{current}") or words.get(f"nav_{current}") or current.title()
    )


class KeysScreen(ModalScreen[None]):
    """?: every key, by the place it works in (AC29)."""

    CSS = """
    KeysScreen { align: center middle; background: $background 70%; }
    #keys-panel { width: 94; max-width: 100%; height: auto; max-height: 100%; border: round $accent; border-title-color: $accent; border-title-style: bold; padding: 1 2; background: $surface; overflow-y: auto; }
    #keys-columns { height: auto; layout: grid; grid-size: 2; grid-gutter: 1 2; grid-rows: auto; }
    KeysScreen.-narrow #keys-columns { grid-size: 1; }
    .keys-group { height: auto; }
    #keys-foot { height: auto; margin-top: 1; color: $muted; }
    /* The other pages' keys, folded under their names (A23 item 35). */
    #keys-others { height: auto; margin-top: 1; }
    KeysScreen Collapsible { height: auto; border: none; padding: 0; margin: 0; background: transparent; }
    KeysScreen Collapsible > Contents { height: auto; padding: 0 0 0 2; }
    KeysScreen CollapsibleTitle { padding: 0; color: $muted; background: transparent; }
    KeysScreen CollapsibleTitle:focus { color: $primary; text-style: bold; background: transparent; }
    KeysScreen CollapsibleTitle:hover { color: $accent; background: transparent; }
    """
    BINDINGS = [Binding("escape,question_mark", "close", "Back", show=False)]

    def __init__(self, *, picker: bool = False, page: str = "") -> None:
        super().__init__()
        self.picker = picker
        #: The page ? was pressed on: its keys come first (Amendment 23, 35).
        self.page = page

    @staticmethod
    def _rows(title: str | None, rows: Sequence[tuple[str, str]]) -> Static:
        text = Text(title or "", style=_style("primary", "bold"))
        for at, (key, words) in enumerate(rows):
            if title or at:
                text.append("\n")
            text.append(f"{key:<11}", style=_style("foreground", "bold"))
            text.append(words, style=_style("muted"))
        return Static(text, classes="keys-group")

    def compose(self) -> ComposeResult:
        panel = VerticalScroll(id="keys-panel", classes="dp-panel")
        groups = tui_design().keys
        mine = next((g for g in groups if self.page and g.page == self.page), None)
        if self.picker:
            panel.border_title = _say(
                "keys_title_page", page=tui_design().picker_keys.title
            )
        elif self.page:
            name = (
                _say("keys_page_main")
                if self.page == "main"
                else _page_title(self.page)
            )
            panel.border_title = _say("keys_title_page", page=name)
        else:
            panel.border_title = _say("keys_title")
        with panel:
            if self.picker:
                with Container(id="keys-columns"):
                    yield self._rows(
                        _say("keys_this_page"), tui_design().picker_keys.rows
                    )
            else:
                # This page, then the keys of everywhere and of the prompt,
                # then every other page folded under its name.
                with Container(id="keys-columns"):
                    if mine is not None:
                        yield self._rows(_say("keys_this_page"), mine.rows)
                    for group in groups:
                        if not group.page or (
                            group.page == "main" and group is not mine
                        ):
                            yield self._rows(group.title, group.rows)
                with Vertical(id="keys-others"):
                    for group in groups:
                        if group.page in ("", "main") or group is mine:
                            continue
                        with Collapsible(
                            title=group.title,
                            collapsed=True,
                            collapsed_symbol=_say("keys_folded"),
                            expanded_symbol=_say("keys_unfolded"),
                        ):
                            yield self._rows(None, group.rows)
            yield Static(
                _say("picker_keys_foot" if self.picker else "keys_foot"),
                id="keys-foot",
            )

    def on_mount(self) -> None:
        self.set_class(self.picker or self.app.size.width < FULL_WIDTH, "-narrow")

    def action_close(self) -> None:
        self.dismiss(None)


# Amended 2026-12-07 (OMN-26620, CodeQL on #7450): plain Callable types. CodeQL
# read the PEP 695 type parameters as locals used before assignment, and ruff
# refuses the older TypeVar form, so the decorator is not generic.
def _when_built(read: Callable[..., None]) -> Callable[..., None]:
    """A read can land while a tab is still being mounted, as when tabs are
    switched quickly. It waits, and is applied once the tab is built; of one
    kind of read, the latest is the one applied (OMN-26620)."""

    @functools.wraps(read)
    def landed(self: _TabbedScreen[Any], /, *args: object, **kwargs: object) -> None:
        if self._built:
            read(self, *args, **kwargs)
        else:
            self._waiting[read.__qualname__] = functools.partial(
                read, self, *args, **kwargs
            )

    return landed


class _TabbedScreen(ModalScreen[_ResultT]):
    """A screen that is one tab of three: Tab and Shift+Tab move between them."""

    TAB: ClassVar[str] = ""
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("tab", "tab(1)", "Next", priority=True, show=False),
        Binding("shift+tab", "tab(-1)", "Previous", priority=True, show=False),
        # Tab moves between the tabs, so the arrows move between a form's
        # fields; a list or an open picker keeps its own arrows.
        Binding("down", "field(1)", "Next field", show=False),
        Binding("up", "field(-1)", "Previous field", show=False),
        Binding("question_mark", "keys", _say("keys_title"), show=False),
    ]

    #: The words key of this page's hint line; "" means ``hint_<TAB>``.
    HINT: ClassVar[str] = ""

    #: True once every part of the tab is mounted.
    _built: bool = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        #: Reads that landed before the tab was built, by kind.
        self._waiting: dict[str, Callable[[], None]] = {}

    def hint_key(self) -> str:
        return self.HINT or f"hint_{self.TAB}"

    def show_hint(self) -> None:
        """Draw the hint line again, after what its keys do changed."""
        for line in self.query(HintLine):
            line.update(_tab_hint(self.hint_key()))

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page=self.TAB))

    #: The part of the tab the setup fills: under a loading indicator
    #: until the first read lands, so the tab itself opens at once.
    BODY: ClassVar[str] = ""
    #: True while the setup this tab shows has not been read yet.
    reading: bool = False

    #: The row of two side-by-side panels that fit their content and end on
    #: one row (2026-12-05); "" when the page has none.
    PAIR: ClassVar[str] = ""
    #: Lists inside a fitted panel, and the rows of panel around each: a list
    #: longer than the window scrolls inside its panel.
    PAIR_INNER: ClassVar[dict[str, int]] = {}

    def _fit_pair(self) -> None:
        """Each panel of the pair may grow to the rows above the key line; the
        grid row makes the shorter as tall as the taller (2026-12-05)."""
        if not self.PAIR or not self.query(self.PAIR) or not self.query("#hint"):
            return
        row = self.query_one(self.PAIR)
        fitted = not self.has_class("-stacked")
        room = (
            self.query_one("#hint").region.y
            - row.content_region.y
            - row.styles.padding.bottom
        )
        for panel in row.query(".dp-panel"):
            panel.styles.max_height = max(room, 6) if fitted else None
        for selector, frame in self.PAIR_INNER.items():
            for widget in self.query(selector):
                widget.styles.max_height = max(room - frame, 3) if fitted else None

    #: The smallest window a tab is laid out for; below it the tab's parts
    #: would be cut off, so one sentence says so instead.
    MIN_SIZE: ClassVar[tuple[int, int]] = (80, 24)
    #: Below this many rows the tab is short: parts that take extra rows
    #: (a bordered search box, the row of space under it) take one.
    SHORT_HEIGHT: ClassVar[int] = 30

    def action_field(self, step: int) -> None:
        """The next or previous field, stopping at the first and the last: Up
        on the search line used to wrap to the buttons, and Enter there left
        the TUI for guided setup (verify pass 2, 2026-11-26)."""
        chain = self.focus_chain
        if self.focused not in chain:
            self.focus_next() if step > 0 else self.focus_previous()
            return
        at = chain.index(self.focused) + step
        if 0 <= at < len(chain):
            chain[at].focus()

    def on_mount(self) -> None:
        # Runs after the tab's own on_mount (Textual calls each class's).
        if self.TAB:
            mount_shell(self, self.TAB)
        if self.reading and self.BODY:
            self.query_one(self.BODY).loading = True
        self.mount(Static("", id="too-small"))
        self._fit_window()
        self.call_after_refresh(self._fit_pair)
        self._stretch_ready = True
        self.call_after_refresh(self._reach_footer)
        self._built = True
        waiting, self._waiting = self._waiting, {}
        for apply in waiting.values():
            apply()

    def _fit_window(self) -> None:
        width, height = self.app.size
        least_width, least_height = self.MIN_SIZE
        small = width < least_width or height < least_height
        self.set_class(small, "-small")
        self.set_class(height < self.SHORT_HEIGHT, "-short")
        if small:
            self.query_one("#too-small", Static).update(
                Text(
                    _say(
                        "tab_too_small",
                        width=width,
                        height=height,
                        min_width=least_width,
                        min_height=least_height,
                    ),
                    style=_style("warning"),
                )
            )

    #: A refresh landed while the first read was still awaited: it is newer.
    _superseded: bool = False
    #: Which reads have landed and are not drawn yet.
    _first_landed: bool = False
    _refresh_landed: bool = False

    def selection_read(self, selection: ModelTuiSelection) -> None:
        """The first setup read landed after this tab opened: show it, unless a
        refresh has already brought a newer one."""
        if not self._superseded:
            self._selection = selection
        self._first_landed = True
        self._draw_selection()

    @_when_built
    def _draw_selection(self) -> None:
        """Draw ``self._selection``, the latest read, once for all that landed."""
        first, self._first_landed = self._first_landed, False
        refreshed, self._refresh_landed = self._refresh_landed, False
        if first:
            self.reading = False
            self._first_read_applied()
        if refreshed and not (first and self.BODY):
            self._show_selection()

    def _first_read_applied(self) -> None:
        if not self.BODY:
            return
        with contextlib.suppress(NoMatches):
            self.query_one(self.BODY).loading = False
            self._first_read_shown()

    def _first_read_shown(self) -> None:
        self._show_selection()
        self._stretch_ready = True
        self.call_after_refresh(self._reach_footer)

    def action_tab(self, step: int) -> None:
        order: list[str] = [spec.id for spec in tui_design().tabs]
        app = self.app
        # Tab Tab: the second steps on from the tab the first is opening.
        here = (app.tab_pending if isinstance(app, OnexTui) else None) or self.TAB
        target = order[(order.index(here) + step) % len(order)]
        if target == "dashboard" and isinstance(app, OnexTui) and app.must_sign_in():
            # It would not open: step over it, so Tab still reaches the rest.
            target = order[(order.index(here) + 2 * step) % len(order)]
        self._leave(target)

    #: The id of the line this tab shows its notes and outcomes in.
    NOTE: ClassVar[str] = ""
    _busy: bool = False
    #: Whether Esc may stop the running action (a read or a test, never a save).
    _stoppable: bool = False
    #: The running action's worker, for Esc to stop.
    _action: Worker[None] | None = None

    def on_resize(self) -> None:
        if self.query("#too-small"):
            self._fit_window()
        self.call_after_refresh(self._fit_pair)
        for panel in self._stretched:  # measured again at the new size
            panel.styles.min_height = None
        self._stretched = []
        self.call_after_refresh(self._reach_footer)

    #: The panels ``_reach_footer`` made taller.
    _stretched: list[Widget] = []

    def _reach_footer(self) -> None:
        """The page's lowest panels reach the row above the key line, as
        Delegation's do (Amendment 23, item 40). A page taller than the
        window scrolls instead, and is left as it is. Run after every layout,
        it settles on one size whatever order the reads land in."""
        hints = self.query("#hint")
        if not hints or self.has_class("-small"):
            return
        # A page with no rows fits its panels to their content instead
        # (screen review R1-13, 2026-12-06).
        rowless = not self.has_rows()
        self.set_class(rowless, "-rowless")
        if rowless:
            for panel in self._stretched:
                panel.styles.min_height = None
            self._stretched = []
            return
        target = hints.first().region.y - 1
        shown = [
            panel
            for panel in self.query(".dp-panel")
            if panel.display and panel.region.area and panel.region.y > 3
        ]
        if not shown:
            return
        lowest = max(panel.region.bottom for panel in shown)
        room = target - lowest
        # Never more than the scrolling body has spare, so nothing below the
        # panel (a note, a hidden panel's margin) is pushed out of sight and
        # no scrollbar appears; a body that came to scroll gives rows back.
        low = next(panel for panel in shown if panel.region.bottom == lowest)
        body = next(
            (
                node
                for node in low.ancestors
                if isinstance(node, Widget)
                and node is not self
                and not isinstance(node, Screen)
                and node.styles.overflow_y in ("auto", "scroll")
            ),
            None,
        )
        if body is not None:
            if body.max_scroll_y > 0:
                room = -body.max_scroll_y if self._stretched else 0
            elif body.scroll_y:
                return
            else:
                drawn = [
                    child.region.bottom + child.styles.margin.bottom
                    for child in body.children
                    if isinstance(child, Widget) and child.display and child.region.area
                ]
                if drawn:
                    room = min(room, body.scrollable_content_region.bottom - max(drawn))
        if not room:
            return
        for panel in shown:
            if panel.region.bottom != lowest or (
                room < 0 and panel not in self._stretched
            ):
                continue
            wanted = max(1, panel.region.height + room)
            if getattr(panel.styles.min_height, "value", None) != wanted:
                panel.styles.min_height = wanted
            if panel not in self._stretched:
                self._stretched = [*self._stretched, panel]

    def _refresh_layout(self, size: Size | None = None, scroll: bool = False) -> None:
        super()._refresh_layout(size, scroll)
        if not scroll and self._stretch_ready:
            self.call_after_refresh(self._reach_footer)

    #: Set once the page is first drawn, so layouts before it are left alone.
    _stretch_ready: bool = False

    def has_rows(self) -> bool:
        """Whether the page has rows to give the room to; a page without
        fits its panels to their content (screen review R1-13, 2026-12-06).
        """
        return True

    def _leave(self, target: str) -> None:
        """Swap this tab for another; this one stays up while the next is read."""
        app = self.app
        if not isinstance(app, OnexTui):
            return
        if self._busy:  # the running action's outcome shows here first
            self._note(_say("still_working"), "warning")
            return
        label = next(
            (t.label.strip() for t in tui_design().tabs if t.id == target), target
        )
        self._note(_say("tab_loading", tab=label))
        app.tab_pending = target
        app.run_worker(app.switch_tab(target), exclusive=True, group="tabs")

    def still_here(self, why: str) -> None:
        """The page asked for did not open: this one stays and says why."""
        self._note(why, "warning")

    def leave_for(self, name: str) -> None:
        """Swap this page for ``name``, as Tab does."""
        self._leave(name)

    def close_page(self) -> None:
        """Close this page, as Esc does."""
        self._close()

    def at_work(self) -> bool:
        """A read, a test or a save runs here, which closing the page would stop."""
        return self._busy

    def _close(self) -> None:
        """Esc or Cancel closes the tab. While a read or a test runs, Esc stops
        it and the tab stays open; while a save runs, it keeps running."""
        if self._busy:
            action = self._action
            if self._stoppable and action is not None:
                # Once stopped, a second Esc waits for it to unwind.
                self._stoppable = False
                action.cancel()
                self._note(_say("action_stopped"), "warning")
                return
            self._note(_say("still_working"), "warning")
            return
        self.dismiss(cast(_ResultT, None))

    #: The words key of this tab's plain problem sentence (tui_design.yaml).
    PROBLEM: ClassVar[str] = "problem_config"

    def _calm(self, text: Text | str) -> Text | str:
        """A line that carries a raw cause (an errno, a path, an exception or an
        environment name) goes to the log; the screen says what to do instead."""
        plain = text.plain if isinstance(text, Text) else text
        if is_dashboard_sentence(plain):  # they name the log (AC37)
            return text
        if re.search(tui_design().words["raw_text_pattern"], plain):
            _LOG.warning("tab problem: %s", plain)
            return Text(_say(self.PROBLEM), style=_style("warning"))
        return text

    def _problem(self, error: BaseException) -> None:
        """An action or a read raised: log it, tell the user in plain words."""
        _LOG.warning("tab problem: %r", error)
        with contextlib.suppress(NoMatches):
            self._note(Text(_say(self.PROBLEM), style=_style("warning")))

    def _note(self, text: Text | str, style: str = "muted") -> None:
        text = self._calm(text)
        line = text if isinstance(text, Text) else Text(text, style=_style(style))
        self._put_note(self.query_one(self.NOTE, Static), line)

    #: Whether this page's note line gives up its row while it says nothing.
    NOTE_FOLDS: ClassVar[bool] = False

    def _put_note(self, widget: Static, line: Text | str) -> None:
        widget.update(line)
        if self.NOTE_FOLDS:
            widget.display = bool(str(line))
        self._stretch_again()

    def _stretch_again(self) -> None:
        """A note that comes or goes changes the room: the stretched panels
        are measured again, so the note is never pushed out of sight."""
        if not self._stretched:
            return
        for panel in self._stretched:
            panel.styles.min_height = None
        self._stretched = []
        self.call_after_refresh(self._reach_footer)

    def _note_widget(self) -> Static | None:
        found = self.query(self.NOTE)
        return found.first(Static) if found else None

    def action_undo_removal(self) -> None:
        """u, for as long as the last removal can be undone (AC27)."""
        app = self.app
        if isinstance(app, OnexTui) and app.can_undo():
            self._run(lambda app: app.undo_removal())

    def _run(
        self,
        action: Callable[[OnexTui], Awaitable[Text | str | None]],
        *,
        job: str = "job_working",
        spot: Callable[[], Static | None] | None = None,
        stoppable: bool = False,
    ) -> None:
        """Run an action while the tab stays open, then show how it went and
        what is set up now (OMN-23413: only Esc closes a tab). With ``spot``,
        words that already say what runs, the spinner sits there alone: no
        "working" note and no chip (operator 2026-12-05: one busy sign).
        ``stoppable`` is for a read or a test: Esc stops it and the tab stays
        open. A save is never stoppable: stopped part-way it could leave the
        setup half written (OMN-26611 amendment 4)."""
        app = self.app
        if self._busy or not isinstance(app, OnexTui):
            return
        self._busy = True
        self._stoppable = stoppable
        self._note("" if spot else _say("working_note"))

        async def go() -> None:
            slow = _slow_job(
                self,
                job,
                spot or self._note_widget,
                chip=spot is None,
                stoppable=stoppable,
            )
            try:
                outcome = await action(app)
                # The action has ended; Esc must not stop the read that shows it.
                self._stoppable = False
                try:
                    self._selection = await app.load_selection()
                    self._show_selection()
                except Exception as error:
                    # The action worked; only showing it again failed.
                    slow.stop()
                    _LOG.warning("tab problem: %r", error)
                    refresh = _say("problem_refresh")
                    self._note(
                        Text(f"{outcome} {refresh}" if outcome else refresh)
                        if not isinstance(outcome, Text)
                        else Text.assemble(outcome, " ", refresh),
                        "warning",
                    )
                    return
                slow.stop()
                if outcome is not None:
                    self._note(outcome)
            except Exception as error:
                slow.stop()
                self._problem(error)
            finally:
                slow.stop()
                self._busy = False
                self._stoppable = False
                self._action = None

        self._action = self.run_worker(go(), exclusive=True, group="tab-action")

    _selection: ModelTuiSelection

    def refresh_selection(self) -> None:
        """Read the setup again in the background and show it (a tab opened
        from the setup as last read)."""
        app = self.app
        if not isinstance(app, OnexTui):
            return

        async def go() -> None:
            try:
                selection = await app.load_selection()
                self._superseded = self.reading
                self._selection = selection
                self._refresh_landed = True
                self._draw_selection()
            except Exception as error:
                self._refresh_failed(error)

        self.run_worker(go(), exclusive=True, group="tab-refresh")

    @_when_built
    def _refresh_failed(self, error: BaseException) -> None:
        self._problem(error)

    def _show_selection(self) -> None:
        """Show ``self._selection`` again after an action changed it."""
        self.query_one("#summary", Static).update(_summary_text(self._selection))


class _Choices(SelectList):
    """Choices, the one Enter takes marked."""

    def __init__(self, words: Mapping[str, str], *, id: str) -> None:
        super().__init__({k: _say(w) for k, w in words.items()}, id=id)


_GATE_SECONDS = 3.0
#: The longest name shown at the top right.
_NAME_CELLS = 32
# The sign-in command's --code output shares a stream with diagnostics.
_SIGN_IN_CODE_LINE = re.compile(
    r"If the link does not open automatically, please visit https?://\S+"
    r" and enter code .+ to complete sign-in\."
)
_SIGN_IN_WAIT_LINE = "Waiting for sign-in to complete..."
#: `onex login --create-token` (sign-in node cli.py): its link and code, and its wait (AC15).
_TOKEN_CODE_LINE = re.compile(
    r"To create a long-lived sign-in for .+, open https?://\S+ on any device"
    r" and enter the code \S+|Or open https?://\S+"
)
_TOKEN_WAIT_LINE = "Waiting for you to approve the sign-in..."
# What `settings_view` says during a switch: the first is shown as written, the
# second ends in the server's raw reason and gets plain words instead.
_SIGNED_OUT_LINE = re.compile(
    r"Signed out of [\w. -]+?"
    r" (\([^\s()]+@[^\s()]+\) first|on this machine; it is not available)\."
)
_UNCONFIRMED_LINE = "The server-side sign-out could not be confirmed:"
# `onex logout` exits 0 with this when only this machine is known to be signed out.
_UNCONFIRMED_LOGOUT_LINE = (
    "The sign-out was done on this machine, but the server-side sign-out "
    "could not be confirmed:"
)
#: How much of a failed command's output is kept for the DEBUG log.
_LOGGED_LINES = 20


def _log_failed_command(command: str, code: int, said: Iterable[str]) -> None:
    """The raw words of a failed sign-in or sign-out, for the DEBUG log only.

    The line carrying the sign-in code is left out.
    """
    kept = "\n".join(x for x in said if not _SIGN_IN_CODE_LINE.search(x))
    _LOG.debug("onex %s did not finish (%s): %s", command, code, kept)


class SignInScreen(Screen[None]):
    """The first screen while nobody is signed in (OMN-25070): sign in, or leave.

    It closes only when the stored sign-in is there, never on what a command said.
    """

    CSS = """
    SignInScreen { background: $background; }
    #gate-mark { width: 100%; height: auto; text-align: center; margin-top: 1; }
    #gate-box { width: 100%; height: auto; border: round $border; padding: 1 1; margin-top: 1; }
    #gate-title { width: 100%; text-style: bold; color: $primary; }
    #gate-about { width: 100%; }
    /* Under the box, indented to its text (A23 item 22). */
    #gate-said { width: 100%; height: auto; padding: 0 2; margin-top: 1; }
    #gate-typed { width: 100%; height: auto; padding: 0 2; }
    #gate-choices { height: auto; max-height: 4; border: none; padding: 0 2; margin-top: 1; background: $background; }
    #gate-keys { width: 100%; height: auto; padding: 0 2; margin-top: 1; color: $text-muted; }
    #gate-choices > .option-list--option { padding: 0; }
    """
    # No ? here: the sign-in gate wins, no window opens behind it (A23 f12,
    # test_g1_no_key_gets_past). The other dialogs keep ? (A23 f4, item 1).
    BINDINGS = [
        Binding("escape", "cancel", show=False),
        # Priority: Enter with something typed runs it; with nothing typed it
        # chooses, as the list would (OMN-25070 0.0.4, B1).
        Binding("enter", "enter", show=False, priority=True),
        Binding("backspace", "erase", show=False, priority=True),
    ]

    def __init__(
        self, *, again: bool = False, replaces: bool | None = None, token: bool = False
    ) -> None:
        super().__init__()
        #: OMN-27629 AC15: this sign-in makes the long-lived token.
        self._token = token
        #: What was typed here: only /update and quit run behind this screen.
        self._typed = ""
        #: Opened from /login or Settings: it starts at once, and Close keeps onex.
        self.again = again
        #: Whether it replaces a sign-in that exists (`onex login --again`).
        self._replaces = again if replaces is None else replaces
        self._heard: list[str] = []
        self._raw: deque[str] = deque(maxlen=_LOGGED_LINES)
        self._signing = False

    def compose(self) -> ComposeResult:
        yield Static(id="gate-mark")
        with Vertical(id="gate-box"):
            yield Static(_say("gate_title"), id="gate-title")
            yield Static(_say("gate_about"), id="gate-about")
        yield Static(id="gate-said")
        yield Static(id="gate-typed")
        choices = {"sign-in": "gate_sign_in"}
        if not self.again:  # OMN-27629: sign-in is optional for local work
            choices["local"] = "gate_local"
        choices["exit"] = "gate_close" if self.again else "gate_exit"
        yield _Choices(choices, id="gate-choices")
        yield Static(_say("gate_keys"), id="gate-keys")

    def on_mount(self) -> None:
        self._fit()
        if self.again:
            # /login's box was the question; this is the answer.
            self._choices(False)
            self.call_after_refresh(self._begin)
        else:
            app = cast(OnexTui, self.app)
            self.say(_say(app.gate_notice or "gate_please"))
            app.gate_notice = ""
            self._choices(True)

    def on_resize(self) -> None:
        self._fit()

    def _fit(self) -> None:
        welcome = tui_design().welcome
        mark = self.query_one("#gate-mark", Static)
        mark.display = (
            self.app.size.width >= welcome.min_width
            and self.app.size.height >= welcome.min_height
        )
        mark.update(welcome_renderable(diagram=False))

    def say(self, text: str) -> None:
        shown = Text(text)
        shown.highlight_regex(r"https?://\S+", _style("accent") + " underline")
        shown.highlight_regex(
            r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b(?! *\S*/)", _style("accent")
        )
        self.query_one("#gate-said", Static).update(shown)

    def _choices(self, shown: bool) -> None:
        """The choices are for when no sign-in is waiting."""
        box = self.query_one("#gate-choices", OptionList)
        box.display = shown
        self.query_one("#gate-keys", Static).display = shown
        if shown:
            box.focus()

    def _begin(self) -> None:
        app = cast(OnexTui, self.app)
        if self.is_attached and not app.busy():
            argv = (*_LOGIN_ARGV, "--again") if self._replaces else _LOGIN_ARGV
            app.run_sign_in(self, _TOKEN_ARGV if self._token else argv)
        elif self.is_attached and not self._signing:
            # Another task is running: the choices stay, Esc leaves that task alone.
            self.say(_say("task_running"))
            self._choices(True)

    def _can_type(self) -> bool:
        return not self.again and not self._signing

    def _show_typed(self) -> None:
        self.query_one("#gate-typed", Static).update(
            Text(f"{tui_design().glyphs.prompt} {self._typed}") if self._typed else ""
        )

    def on_key(self, event: events.Key) -> None:
        if self._can_type() and event.is_printable and event.character:
            event.stop()
            self._typed += event.character
            self._show_typed()

    def action_erase(self) -> None:
        if self._typed and self._can_type():
            self._typed = self._typed[:-1]
            self._show_typed()

    async def action_enter(self) -> None:
        if not self._typed or not self._can_type():
            self.query_one("#gate-choices", OptionList).action_select()
            return
        typed, self._typed = self._typed, ""
        self._show_typed()
        await cast(OnexTui, self.app).run_typed(typed)

    def action_cancel(self) -> None:
        app = cast(OnexTui, self.app)
        if self._typed:
            self._typed = ""
            self._show_typed()
        elif self.again and not self._signing:
            self.dismiss()
        else:
            app.cancel_task()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        app = cast(OnexTui, self.app)
        if event.option_id == "exit" and self.again:
            self.dismiss()
        elif event.option_id == "exit":
            app.cancel_task()
            app.exit(0)
        elif event.option_id == "local":
            choose_local_only()
            app.toast(_say("gate_local_toast"), "success")
            self.dismiss()
        else:
            self._begin()

    def _hear(self, line: str) -> None:
        self._raw.append(line)
        if line in (_SIGN_IN_WAIT_LINE, _TOKEN_WAIT_LINE) or (
            line.isprintable()
            and (_SIGN_IN_CODE_LINE.fullmatch(line) or _TOKEN_CODE_LINE.fullmatch(line))
        ):
            self._heard.append(line)
            self.say("\n".join([*self._heard[-6:], *_sign_in_wait_hints()]))

    def _stopped(self, words: str) -> None:
        self.say(_say(words))
        self._choices(True)

    def _failed(self) -> None:
        again = cast(OnexTui, self.app).sign_command_failed("login")
        # A23 item 22 (AC134): a known cause is said as itself, every time.
        cause = _sign_in_cause("\n".join(self._raw))
        self._stopped(cause or ("gate_failed_again" if again else "gate_failed"))

    async def sign_in(self, runner: ProtocolTuiRunner, argv: tuple[str, ...]) -> None:
        self._heard = []
        self._raw.clear()
        self._choices(False)
        self.say("\n".join(_sign_in_wait_hints()))
        self._signing = True
        try:
            code = await runner.stream(argv, self._hear)
        except asyncio.CancelledError:
            if self.is_attached:
                self._stopped("gate_cancelled")
            raise
        except OSError:
            _LOG.debug("the sign-in could not start", exc_info=True)
            self._failed()
            return
        finally:
            self._signing = False
        if code or signed_in_account() is None:
            _log_failed_command("login", code, self._raw)
            self._failed()
            return
        app = cast(OnexTui, self.app)
        app.sign_command_worked("login")
        app.toast(
            _say("stay_done_toast" if self._token else "signed_in_toast"), "success"
        )
        app.show_account(signed_in_account())
        app.refresh_status_soon()
        self.again = False
        app.sync_gate()
        if not self._token:
            # OMN-27629 AC15: then the long-lived sign-in, as onex setup offers it.
            app.call_later(app.offer_stay_signed_in)


#: Why `onex login` failed, read from its own words (sign-in node cli.py and
#: handler_onex_sign_in.py), first match first: the words key that says it.
_SIGN_IN_CAUSES = (
    (
        "gate_failed_offline",
        re.compile(
            r"cannot reach the sign-in server|could not reach"
            r"|did not answer as a sign-in server",
            re.I,
        ),
    ),
    ("gate_failed_cancelled", re.compile(r"cancelled|denied", re.I)),
    ("gate_failed_expired", re.compile(r"code expired", re.I)),
    (
        "gate_failed_server",
        re.compile(
            r"answered HTTP \d|does not offer|code sign-in failed"
            r"|refused the sign-in \(5\d\d\)|could not sign you in",
            re.I,
        ),
    ),
    ("gate_failed_timeout", re.compile(r"timed out|took too long", re.I)),
)


def _sign_in_cause(said: str) -> str | None:
    """The words key for why a sign-in failed, or None when it is not known."""
    return next((key for key, found in _SIGN_IN_CAUSES if found.search(said)), None)


def _sign_in_wait_hints() -> list[str]:
    """Under a waiting sign-in: how to leave, and over ssh, where the link
    opens (AC44). An ssh session cannot open a browser on this machine."""
    hints = [_say("gate_wait_cancel")]
    if any(
        os.environ.get(name) for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
    ):
        hints.append(_say("gate_wait_any_device"))
    return hints


class SignedInScreen(ModalScreen[str | None]):
    """/login while signed in: who it is, the choice to sign in again, and for a
    short sign-in, to stay signed in (OMN-27629 AC15). Dismissed with the choice."""

    CSS = """
    SignedInScreen { align: center bottom; background: $background 60%; }
    #si-box { width: 100%; height: auto; border: round $border; padding: 0 2; margin: 0 1 1 1; background: $background; }
    #si-account, #si-keys { color: $text-muted; }
    #si-account, #si-choices { margin-top: 1; }
    #si-keys { margin-top: 1; }
    #si-choices { height: auto; max-height: 4; border: none; background: $background; padding: 0; }
    #si-choices > .option-list--option { padding: 0; }
    """
    BINDINGS = [
        Binding("escape", "close", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        # ? works in every window, dialogs too (A23 f4, item 1).
        self.app.push_screen(KeysScreen(page="main"))

    def __init__(self, account: str) -> None:
        super().__init__()
        self._account = account

    def compose(self) -> ComposeResult:
        with Vertical(id="si-box"):
            yield Static(_say("signed_in_title"), id="si-title")
            yield Static(
                Text(_say("signed_in_as", account=self._account)), id="si-account"
            )
            choices = {"again": "signed_in_again"}
            if stay_signed_in_offered():
                choices["stay"] = "signed_in_stay"
            choices["close"] = "gate_close"
            yield _Choices(choices, id="si-choices")
            yield Static(_say("signed_in_keys"), id="si-keys")

    def on_mount(self) -> None:
        self.query_one("#si-choices", OptionList).focus()

    def action_close(self) -> None:
        self.dismiss(None)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(event.option_id)


class StaySignedInScreen(ModalScreen[bool]):
    """After a sign-in that is the short kind: the long-lived token, as onex setup
    offers it, Not now by default (OMN-27629 AC15, screen 1)."""

    CSS = """
    StaySignedInScreen { align: center bottom; background: $background 60%; }
    #stay-box { width: 100%; height: auto; border: round $border; padding: 0 2; margin: 0 1 1 1; background: $background; }
    #stay-keys { color: $text-muted; }
    #stay-said, #stay-choices, #stay-keys { margin-top: 1; }
    #stay-choices { height: auto; max-height: 4; border: none; background: $background; padding: 0; }
    #stay-choices > .option-list--option { padding: 0; }
    """
    BINDINGS = [
        Binding("escape", "not_now", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="main"))

    def __init__(self, account: str) -> None:
        super().__init__()
        self._account = account

    def compose(self) -> ComposeResult:
        with Vertical(id="stay-box"):
            yield Static(
                Text(
                    _say("signed_in_as", account=self._account)
                    + "\n\n"
                    + _say("stay_question")
                ),
                id="stay-said",
            )
            yield _Choices({"no": "stay_not_now", "yes": "stay_yes"}, id="stay-choices")
            yield Static(_say("signed_in_keys"), id="stay-keys")

    def on_mount(self) -> None:
        self.query_one("#stay-choices", OptionList).focus()

    def action_not_now(self) -> None:
        self.dismiss(False)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(event.option_id == "yes")


class RemoveProviderScreen(ModalScreen[bool]):
    """Asked before a provider is removed; Cancel is chosen until the user
    moves to Remove, so Enter on a slip keeps the key (Y6)."""

    CSS = """
    RemoveProviderScreen { align: center middle; background: $background 60%; }
    #rm-box { width: 60; max-width: 90%; height: auto; border: round $error; border-title-color: $error; border-title-style: bold; padding: 1 2; background: $background; }
    #rm-question { height: auto; }
    #rm-buttons { height: 1; margin-top: 1; align-horizontal: right; }
    #rm-buttons Button { height: 1; min-width: 10; border: none; margin: 0 0 0 2; }
    #rm-yes { color: $error; }
    RemoveProviderScreen.-last #rm-box { border: round $warning; border-title-color: $warning; }
    RemoveProviderScreen.-last #rm-question { color: $warning; }
    """
    BINDINGS = [
        Binding("escape", "keep", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="config"))

    def __init__(
        self, question: str, *, last: bool = False, title: str | None = None
    ) -> None:
        super().__init__()
        self._question = question
        self._title = title or _say("remove_title")
        #: The last provider tasks can use: said in amber, Keep it / Remove
        #: anyway (OMN-26620 amendment 15).
        self._last = last

    def compose(self) -> ComposeResult:
        with Vertical(id="rm-box"):
            yield Static(self._question, id="rm-question")
            with Horizontal(id="rm-buttons"):
                yield Button(
                    _say("button_keep_it" if self._last else "button_cancel"),
                    id="rm-cancel",
                )
                yield Button(
                    _say("button_remove_anyway" if self._last else "button_remove"),
                    id="rm-yes",
                )

    def on_mount(self) -> None:
        self.query_one("#rm-box").border_title = self._title
        if self._last:
            self.add_class("-last")
        self.query_one("#rm-cancel", Button).focus()

    def action_keep(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "rm-yes")


class KeyScreen(ModalScreen[str | None]):
    """A provider's key, or a server's URL, asked in a window over the providers
    table (operator 2026-11-26: "if that is not configured then api key enter
    pop window open"). Where the key goes and where to create one show first,
    both written from the provider's official docs; the key is checked as it
    is typed; Enter or Save returns it, Esc or Cancel returns nothing."""

    CSS = """
    KeyScreen { align: center middle; background: $background 60%; }
    /* On the page's own ground, with a margin to the page's frame at 80
       columns (screen review R1-09). */
    #ks-box { width: 78; max-width: 90%; height: auto; border: round $primary; border-title-color: $primary; border-title-style: bold; padding: 1 2; background: $background; }
    #ks-rail { height: 1; margin-bottom: 1; }
    #ks-host, #ks-hint, #ks-examples { height: auto; color: $text-muted; }
    #ks-examples { margin-top: 1; }
    #ks-box .-empty { display: none; }
    #ks-row, #ks-key-row { height: 3; margin-top: 1; border: round $border; border-title-color: $text-muted; }
    #ks-row:focus-within, #ks-key-row:focus-within { border: round $primary; }
    #ks-key { width: 1fr; height: 1; border: none; padding: 0 1; background: transparent; }
    #ks-field { width: 1fr; height: 1; border: none; padding: 0 1; background: transparent; }
    #ks-mark { width: auto; padding: 0 1; }
    #ks-check { height: auto; color: $text-muted; }
    #ks-buttons { height: 1; margin-top: 1; align-horizontal: right; }
    #ks-buttons Button { height: 1; min-width: 10; border: none; margin: 0 0 0 2; }
    """
    BINDINGS = [
        Binding("escape", "close", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="config"))

    def __init__(
        self,
        provider: str,
        *,
        change: bool,
        runner: ProtocolTuiRunner,
        list_models: ListModels | None,
        url: str | None = None,
    ) -> None:
        super().__init__()
        self._provider = provider
        self._change = change
        self._runner = runner
        self._list_models: ListModels = list_models or _list_for_window
        self._url = url
        self._timer: Timer | None = None
        #: The value whose check passed; only it can be saved (AC61, AC52).
        self._passed: str | None = None
        self.tested_catalog: TestedCatalog | None = None
        self._testing: str | None = None
        #: Enter came before the check ended: save when it passes.
        self._save_when_passed = False
        #: A Save that passed while a window over this one was open.
        self._passed_under: str | None = None

    @property
    def _busy(self) -> bool:
        """A Save waiting on its check is this window's job: Ctrl+C asks before
        it is cut (AC39). A check nobody asked to save is not."""
        return self._save_when_passed

    def on_screen_resume(self) -> None:
        kept, self._passed_under = self._passed_under, None
        if kept is not None and kept == self._passed:
            self.dismiss(_address_or_key(kept))

    def forget_save(self) -> None:
        """Stop it and quit: a Save still checked, or passed under the
        question, is not kept (AC39)."""
        self._save_when_passed = False
        self._passed_under = None

    def compose(self) -> ComposeResult:
        hosted = _hosted(self._provider)
        yield HintLine(_tab_hint("add_key_hint"))
        with Vertical(id="ks-box"):
            if not self._change:
                yield Static(_step_rail(self._provider), id="ks-rail")
            host = _key_host(self._provider) if hosted else None
            yield Static(
                _say("card_host", host=host) if host else "",
                id="ks-host",
                classes="" if host else "-empty",
            )
            yield Static(_hint(self._provider), id="ks-hint")
            with Horizontal(id="ks-row"):
                yield Input(
                    value="" if hosted else (self._url or ""),
                    placeholder=_say(
                        "key_placeholder"
                        if hosted
                        else "url_placeholder_hosted"
                        if _keyed_server(self._provider)
                        else "url_placeholder"
                    ),
                    password=hosted,
                    id="ks-field",
                )
                yield Static("", id="ks-mark")
            if _keyed_server(self._provider):  # its key, under its address
                with Horizontal(id="ks-key-row"):
                    yield Input(
                        placeholder=_say("key_placeholder"), password=True, id="ks-key"
                    )
            elif not hosted:  # OMN-27629 AC16: what an address looks like
                yield Static(Text(_say("local_examples")), id="ks-examples")
            yield Static("", id="ks-check", classes="-empty")
            with Horizontal(id="ks-buttons"):
                yield Button(_say("button_cancel"), id="ks-cancel")
                yield Button(
                    _say("button_save" if self._change else "add_test_button"),
                    variant="primary",
                    id="ks-save",
                )

    def on_mount(self) -> None:
        label = _label(self._provider)
        hosted = _hosted(self._provider)
        title = (
            ("key_change_title" if self._change else "key_add_title")
            if hosted
            else "url_add_title"
        )
        self.query_one("#ks-box").border_title = _say(title, provider=label)
        self.query_one("#ks-row").border_title = _say(
            "key_box" if hosted else "add_address"
        )
        for row in self.query("#ks-key-row"):
            row.border_title = _say("key_box")
        self.query_one("#ks-field", Input).focus()
        if not hosted and self._url:
            self._schedule()

    def _value(self) -> str:
        """What was typed: the key, or the address; for OpenAI-compatible the
        address and the key together, so a change to either is a new check."""
        typed = self.query_one("#ks-field", Input).value.strip()
        if _keyed_server(self._provider):
            return typed + "\n" + self._typed_key()
        return typed

    def _typed_key(self) -> str:
        boxes = self.query("#ks-key").results(Input)
        return next((box.value.strip() for box in boxes), "")

    @property
    def entered_key(self) -> SecretStr | None:
        """OpenAI-compatible's key, kept in memory for the models step only."""
        key = self._typed_key()
        return SecretStr(key) if key else None

    def _incomplete(self, value: str) -> bool:
        """An address with no key (or a key with no address) is not checked."""
        if not _keyed_server(self._provider):
            return not value
        address, _, key = value.partition("\n")
        return not address or not key

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        self._passed = None
        self._save_when_passed = False
        self._mark(None, "")
        self._schedule()

    def _schedule(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        self._timer = self.set_timer(tui_design().auto_find_seconds, self._check)

    def _check(self) -> None:
        value = self._value()
        if self._testing == value or self._passed == value:
            return
        if self._incomplete(value) or (
            _hosted(self._provider) and len(value) < tui_design().min_key_length
        ):
            return
        self.run_worker(self._read(value), exclusive=True, group="ks-check")

    async def _read(self, value: str) -> None:
        """Read the model list with what was typed: the key works, or why not (T4)."""
        if self._testing == value or self._passed == value:
            return
        self._testing = value
        self._mark(None, _say("add_testing"))
        failure: str | None = None
        try:
            if _hosted(self._provider):
                listing = await asyncio.to_thread(
                    self._list_models, self._provider, value
                )
                tested: TestedCatalog = listing
                count = len(listing.models)
                ok = listing.outcome == "listed"
                rejected = listing.outcome == "rejected"
                failure = _listing_problem(listing, self._provider)
            else:
                address, _, key = value.partition("\n")
                code, out, _ = await self._runner.capture(
                    ("models", "discover", "--url", address)
                    + (("--api-key",) if key else ())
                    + ("--json",),
                    stdin=key or None,  # the key goes on stdin, never into argv
                )
                _, found = _discovered_models(out)
                tested = tuple(found)
                count, ok, rejected = len(found), not code and bool(found), False
                # Exit 0 is a server that answered (T1-4): it lists nothing.
                failure = _say(
                    "add_server_empty" if not code else "add_server_unreachable"
                )
        except Exception:
            if self.is_mounted and value == self._value():
                self._save_when_passed = False
                self._passed = None
                self._mark(
                    "add_not_tested",
                    _say(
                        "add_unreachable"
                        if _hosted(self._provider)
                        else "add_server_unreachable",
                        provider=_label(self._provider),
                    ),
                )
            return
        finally:
            if self._testing == value:
                self._testing = None
        if value != self._value():  # typed on meanwhile
            return
        self.tested_catalog = tested if ok else None
        self._passed = value if ok else None
        if ok and self._save_when_passed:
            self._save_when_passed = False  # one close, however many checks end
            if self.app.screen is self:
                self.dismiss(_address_or_key(value))
            else:  # closing now would close the window over this one
                self._passed_under = value
            return
        self._save_when_passed = False
        if ok:
            self._mark(
                "key_valid" if _hosted(self._provider) else "url_valid",
                _say("models_available", count=count),
            )
        elif rejected:
            self._mark(
                "add_refused", _say("add_bad_key", provider=_label(self._provider))
            )
        else:
            self._mark(
                "add_not_tested",
                failure or _say("add_unreachable", provider=_label(self._provider)),
            )

    def _mark(self, word: str | None, said: str) -> None:
        with contextlib.suppress(NoMatches):
            mark = self.query_one("#ks-mark", Static)
            if word is None:
                mark.update("")
            else:
                colour = "success" if word in ("key_valid", "url_valid") else "warning"
                mark.update(Text(_say(word), style=_style(colour)))
            if not self._change:
                self.query_one("#ks-save", Button).label = _say(
                    "add_choose_models" if self._passed else "add_test_button"
                )
            problem = word in ("add_refused", "add_not_tested")
            result = self.query_one("#ks-check", Static)
            result.set_class(not said, "-empty")
            result.update(Text(said, style=_style("warning" if problem else "muted")))
            for rail in self.query("#ks-rail").results(Static):
                rail.update(_step_rail(self._provider, self._passed is not None))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._save()

    def _save(self) -> None:
        """Only a value whose check passed is kept: one not checked yet is
        checked now and kept when it passes; one that failed stays here with
        its reason, and nothing is saved (AC61, AC52)."""
        value = self._value()
        if self._incomplete(value):
            self._mark(None, _say("key_first", provider=_label(self._provider)))
            return
        if value == self._passed:
            self.dismiss(_address_or_key(value))
            return
        self._save_when_passed = True
        if self._timer:
            self._timer.stop()
        if self._testing == value:
            return
        self.run_worker(self._read(value), exclusive=True, group="ks-check")

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "ks-save":
            self._save()
        else:
            self.dismiss(None)


#: The CLI's own words when it refuses to remove the last usable provider
#: (handler_model_keys.refuse_last_usable).
_LAST_REFUSAL = "is the last model delegation can use"


def _removes_last_runnable(
    entries: Sequence[ModelCatalogEntry], removed: Sequence[ModelCatalogEntry]
) -> bool:
    runnable = models_that_can_run(entries)
    targets = {entry_key(entry) for entry in removed}
    return bool(runnable) and all(entry_key(entry) in targets for entry in runnable)


def _when_words(when: datetime | None) -> str | None:
    """ "today 09:12", or the day and time; None when nothing was recorded."""
    if when is None:
        return None
    local = when.astimezone()
    clock = f"{local:%H:%M}"
    if local.date() == datetime.now().astimezone().date():
        return _say("config_today", time=clock)
    return f"{local:%b} {local.day} {clock}"


def _new_key_choice(
    selection: ModelTuiSelection, provider: str, key: str
) -> ModelTuiSetupChoice:
    """A new key stored with every model the provider has; the key goes on
    stdin, never on the command line."""
    models = tuple(
        e.model_id
        for e in selection.entries
        if e.provider == provider and not e.server_url
    )
    return ModelTuiSetupChoice(
        provider=provider, url=None, models=models, key=SecretStr(key)
    )


#: Rows of the providers table that are not a provider: gaps and the heading
#: the cursor steps over.
_NONE_ROW, _HEAD_ROW = "_none", "_head"
_GAP_ABOVE, _GAP_BELOW = "_gap1", "_gap2"
_STEPPED_OVER = ("_gap", _HEAD_ROW, _NONE_ROW)
#: What the row key of a model server found on this computer starts with (AC190).
_HERE = "here:"
#: Below this width the Providers panels are stacked, the details under the list.
_STACK_WIDTH = 120
#: The rows the provider list cannot have, below 30 rows and from 30 on (AC192): the
#: page head, the key line, the borders, the blank rows and the search line; with the
#: Details under the list, their frame too. "tight" has no blank rows and no search line;
#: "tightest" has no blank row above the keys either.
_ROWS_TAKEN: dict[str, tuple[int, int]] = {
    "beside": (10, 12),
    "stacked": (15, 17),
    "tight": (10, 11),
    "tightest": (9, 10),
}
#: The fewest provider rows that stay on the screen, and lines of Details under them.
_LIST_LEAST = 3
_DETAILS_LEAST: dict[str, int] = {"beside": 0, "stacked": 2, "tight": 2, "tightest": 1}
#: The provider list's name column at its narrowest (the heading fits it), its
#: model count column, and the room a status keeps.
_NAME_LEAST, _COUNT_WIDTH, _STATUS_ROOM = 19, 11, 24


class _ProviderRows(SelectTable):
    """The providers table: the cursor steps over the gaps and the heading, and
    Up on the first row moves to the search above."""

    def _key_at(self, row: int) -> str:
        key = self.coordinate_to_cell_key(Coordinate(row, 0)).row_key.value
        return str(key)

    def _next_row(self, start: int, step: int) -> int | None:
        row = start + step
        while 0 <= row < self.row_count:
            if not self._key_at(row).startswith(_STEPPED_OVER):
                return row
            row += step
        return None

    def first_row(self) -> int | None:
        return self._next_row(-1, 1)

    def action_cursor_up(self) -> None:
        row = self._next_row(self.cursor_row, -1)
        if row is None:
            cast("ProvidersScreen", self.screen).open_search()
        else:
            self.move_cursor(row=row)

    def action_cursor_down(self) -> None:
        row = self._next_row(self.cursor_row, 1)
        if row is not None:
            self.move_cursor(row=row)

    def watch_cursor_coordinate(
        self, old_coordinate: Coordinate, new_coordinate: Coordinate
    ) -> None:
        super().watch_cursor_coordinate(old_coordinate, new_coordinate)
        # A click or a page key can land on a row that holds nothing.
        row = new_coordinate.row
        if row < self.row_count and self._key_at(row).startswith(_STEPPED_OVER):
            step = 1 if row >= old_coordinate.row else -1
            to = self._next_row(row, step)
            if to is None:
                to = self._next_row(row, -step)
            if to is not None:
                self.move_cursor(row=to)

    def on_resize(self) -> None:
        if isinstance(self.screen, ProvidersScreen):
            self.screen.fit_columns()

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        self.call_after_refresh(self.say_more_below)

    def say_more_below(self) -> None:
        """A list with rows out of sight below says how many on its panel's
        bottom border; a list that fits says nothing (screen review R1-14).
        """
        seen = int(self.scroll_y) + self.scrollable_content_region.height
        if self.show_header:
            seen -= self.header_height
        below = sum(
            not self._key_at(row).startswith(_STEPPED_OVER)
            for row in range(max(seen, 0), self.row_count)
        )
        cue = _say("list_more_below", count=below) if below else ""
        for node in self.ancestors:
            if isinstance(node, Panel):
                if str(node.border_subtitle or "") != cue:
                    node.border_subtitle = cue
                return


class ProvidersScreen(_TabbedScreen[None]):
    """/config (AC26, D+ page 02): your providers, then the ones available to
    add, and the Details of the one the cursor is on. Enter on a provider you
    have not added asks for its key in a window; on one of yours, and on a model
    server found on this computer (AC190), it opens its models on the Model tab.
    K changes a key, T tests, X removes, A adds."""

    TAB = "config"
    NOTE = "#note"
    PAIR = "#form"
    #: The list: the panel's border, the search line and the row under the list.
    #: The Details: the border and the rows above and below it.
    PAIR_INNER: ClassVar[dict[str, int]] = {"#providers": 4, "#details-scroll": 4}
    NOTE_FOLDS = True
    BODY = "#providers"
    AUTO_FOCUS = "#providers"
    PROBLEM = "problem_config"

    CSS = """
    /* Side by side, the two panels fit their content and end on one row (2026-12-05). */
    ProvidersScreen.-shelled #form { layout: grid; grid-size: 2; grid-columns: 1fr 1fr; grid-rows: auto; grid-gutter: 0 1; height: auto; padding: 1 0 1 1; }
    ProvidersScreen #providers-panel, ProvidersScreen #details-panel { height: 100%; }
    ProvidersScreen.-stacked #form { layout: vertical; height: 1fr; padding: 1 0 1 1; }
    ProvidersScreen.-stacked #providers-panel { width: 100%; }
    ProvidersScreen.-stacked #details-panel { width: 100%; height: 1fr; margin: 1 0 0 0; }
    #provider-search { height: 1; border: none; padding: 0 2; background: $background; }
    #providers { height: auto; margin-bottom: 1; background: transparent; scrollbar-size-vertical: 1; scrollbar-color: $border; scrollbar-background: $background; }
    ProvidersScreen.-stacked #providers { height: 1fr; }
    #note { color: $muted; height: auto; padding: 0 2; margin-bottom: 1; }
    #details-scroll { height: auto; margin: 1 0; scrollbar-size-vertical: 1; scrollbar-color: $border; scrollbar-background: $background; }
    ProvidersScreen.-stacked #details-scroll { height: 1fr; }
    /* No room to spare: the blank rows go, so every provider shows (AC192). */
    ProvidersScreen.-shelled.-stacked.-tight #form { padding: 0 0 1 1; }
    ProvidersScreen.-shelled.-stacked.-tightest #form { padding: 0 0 0 1; }
    ProvidersScreen.-tight #details-panel, ProvidersScreen.-tight #details-scroll { margin: 0; }
    ProvidersScreen.-tight #providers, ProvidersScreen.-tight #note { margin-bottom: 0; }
    ProvidersScreen #providers-panel.-damaged { border: round $error; border-title-color: $error; border-title-style: bold; column-span: 2; }
    #damaged { color: $error; height: auto; padding: 1 2; }
    #details { height: auto; padding: 0 2; }
    """
    BINDINGS = [
        Binding("u", "undo_removal", show=False),
        Binding("escape", "cancel", "Back"),
        # ctrl+k first, before the search box's own (review F3); k as before.
        Binding("ctrl+k", "change_key", priority=True, show=False),
        Binding("k", "change_key", show=False),
        Binding("t", "test", show=False),
        Binding("r", "refresh", show=False),
        Binding("x,delete", "remove", show=False),
        # The Details scroll from the list, where the keyboard stays.
        Binding("pagedown", "details_page(1)", show=False, priority=True),
        Binding("pageup", "details_page(-1)", show=False, priority=True),
    ]

    def __init__(
        self,
        runner: ProtocolTuiRunner,
        list_models: ListModels | None = None,
        read_server: ReadServer | None = None,
        selection: ModelTuiSelection | None = None,
    ) -> None:
        super().__init__()
        self._runner = runner
        self._selection = selection or ModelTuiSelection()
        self._list_models: ListModels = list_models or _list_for_window
        self._read_server: ReadServer = read_server or _default_read_server
        # Where keys are kept and how each one shows (AC62), read when the page opens.
        self._stored_here = True
        self._shown_keys: dict[str, str] = {}

    def compose(self) -> ComposeResult:
        with Horizontal(id="form"):
            with Panel(_say("config_yours"), id="providers-panel"):
                yield Static("", id="damaged")
                # No prompt in it: the picture's blank row, until typed in.
                yield Input(
                    id="provider-search",
                    select_on_focus=False,
                )
                yield _ProviderRows(
                    id="providers",
                    classes="-name-bold",
                    cursor_type="row",
                    show_header=False,
                    cell_padding=0,
                )
            with (
                Panel(_say("config_details"), id="details-panel"),
                VerticalScroll(id="details-scroll", can_focus=False),
            ):
                # What an action said: here it wraps whole and scrolls.
                yield Static("", id="note")
                yield Static("", id="details")

    def on_mount(self) -> None:
        self.query_one("#note").display = False
        self.query_one("#providers", _ProviderRows).painter = self._row_cells
        self.watch(
            self.query_one("#details-scroll"), "scroll_y", self._say_details_below
        )
        self.call_after_refresh(self.fit_columns)
        self._fill()
        self.run_worker(self._read_keys(), exclusive=True, group="keys")
        self._look_here()
        app = self.app
        if isinstance(app, OnexTui) and app.kept_task is not None:
            self._empty_note()  # what is set up may have been read already

    #: The model servers that answered on this computer when last asked (AC190).
    _found: tuple[ModelFoundServer, ...] = ()

    def _look_here(self) -> None:
        """Ask for the model servers of this computer: the page shows meanwhile, and
        the ones that answer are offered. Looking adds nothing."""

        async def look() -> None:
            self._show_found(
                await asyncio.to_thread(lambda: _lazy(_SERVERS).find_local_servers())
            )

        self.run_worker(look(), exclusive=True, group="servers")

    @_when_built
    def _show_found(self, found: tuple[ModelFoundServer, ...]) -> None:
        if found != self._found:
            self._found = found
            self._fill_from_first()
            self._drop_note()
            if not self.reading:
                self._empty_note()

    def _offered_here(self) -> tuple[ModelFoundServer, ...]:
        """The servers found that no model was added from yet."""
        if not self._found:
            return ()
        added = [entry.server_url for entry in self._selection.entries]
        added += [url for _, _, url in self._selection.connections]
        return cast(
            "tuple[ModelFoundServer, ...]",
            _lazy(_SERVERS).not_added(self._found, added),
        )

    def _server(self, key: str | None) -> ModelFoundServer | None:
        """The server found on this computer that the row ``key`` is for."""
        return next((s for s in self._found if key == _HERE + s.base_url), None)

    async def _read_keys(self) -> None:
        """Where the keys are kept, and each one's start and last four (AC62)."""
        hosted = [p for p in self._set_up() if _hosted(p)]
        self._stored_here, self._shown_keys = await cli_config_page.read_keys(
            hosted, Path.home() / ".onex"
        )
        self._show_details()

    def on_resize(self) -> None:
        super().on_resize()
        if self._built:  # before that, on_mount does it
            self._fill()
        self.call_after_refresh(self._resized)

    #: How the panels stand, a key of ``_ROWS_TAKEN``.
    _stand: str = "beside"

    def _room(self) -> int:
        """The most rows the list can have as the panels stand."""
        height = self.app.size.height
        taken = _ROWS_TAKEN[self._stand][height >= self.SHORT_HEIGHT]
        return height - taken - _DETAILS_LEAST[self._stand]

    def _choose_stand(self, lines: int) -> None:
        """Side by side when the window is wide enough; else the Details under the list,
        with as many of the blank rows and the search line as ``lines`` leave room for."""
        self._stand = "beside"
        if self.app.size.width < _STACK_WIDTH:
            for self._stand in ("stacked", "tight", "tightest"):
                if lines <= self._room():
                    break
        self.set_class(self._stand != "beside", "-stacked")
        self.set_class(self._tight, "-tight")
        self.set_class(self._stand == "tightest", "-tightest")

    @property
    def _tight(self) -> bool:
        return self._stand.startswith("tight")

    @_when_built
    def _size_list(self) -> None:
        """Stacked, the list is as tall as its rows and the Details take the rest; a
        message there is read whole, and so are the Details once pgdn was pressed: the
        list scrolls meanwhile."""
        if not self.query("#providers-panel"):  # the page has just closed
            return
        panel = self.query_one("#providers-panel", Panel)
        damaged = panel.has_class("-damaged")
        if self._stand == "beside" or damaged:
            panel.styles.height = "100%" if self._stand == "beside" else "auto"
        if damaged:
            return
        search = self.query_one("#provider-search", Input)
        tight = self._tight
        search.display = not tight or self.focused is search or bool(search.value)
        self.call_after_refresh(self._say_details_below)
        if self._stand == "beside":
            return
        table = self.query_one("#providers", _ProviderRows)
        note = self.query_one("#note")
        said = note.outer_size.height if note.display else 0
        if self._reading is not None:
            said += self.query_one("#details").outer_size.height
        said = max(said - _DETAILS_LEAST[self._stand], 0)
        room = self._room() - said - (tight and search.display)
        lines = sum(row.height for row in table.ordered_rows)
        shown = max(_LIST_LEAST, min(lines, room))
        panel.styles.height = shown + (2 + search.display if tight else 4)
        if shown < lines:  # the bar stays in sight when the list gives rows away
            # Where it is by then: a server that answers meanwhile takes the bar (AC190).
            self.call_after_refresh(lambda: table.move_cursor(row=table.cursor_row))

    def _say_details_below(self) -> None:
        """Details with lines out of sight say so on their border (AC192)."""
        if not self.query("#details-scroll"):
            return
        scroll = self.query_one("#details-scroll", VerticalScroll)
        cue = _say("hint_more") if scroll.max_scroll_y > scroll.scroll_offset.y else ""
        panel = self.query_one("#details-panel", Panel)
        if str(panel.border_subtitle or "") != cue:
            panel.border_subtitle = cue

    def open_search(self) -> None:
        """The keyboard to the search line, drawn first where it was left out."""
        search = self.query_one("#provider-search", Input)
        search.display = True
        search.focus()

    @on(events.DescendantFocus, "#provider-search")
    @on(events.DescendantBlur, "#provider-search")
    def _search_used(self) -> None:
        self._size_list()

    #: The row whose Details are being read, with the list's rows given to them.
    _reading: str | None = None

    def _read_details(self, row: str | None) -> None:
        if self._reading != row:
            self._reading = row
            self._size_list()

    def action_details_page(self, step: int) -> None:
        """A page of the Details. Under the list the first pgdn opens them, and pgup at
        their top, or moving the bar, brings the list back (AC192)."""
        scroll = self.query_one("#details-scroll", VerticalScroll)
        opens = step > 0 and self._reading is None and scroll.max_scroll_y > 0
        if opens and self._stand != "beside":
            self._read_details(self._row_key())
        elif step > 0:
            scroll.scroll_page_down(animate=False)
        elif scroll.scroll_offset.y > 0:
            scroll.scroll_page_up(animate=False)
        else:
            self._read_details(None)

    def _widths(self) -> tuple[int, int, int]:
        """The name, model count and status columns."""
        room = self.query_one("#providers", _ProviderRows).size.width - 1
        longest = max((len(e.label) for e in self._ordered()), default=0)
        most = max(room - _COUNT_WIDTH - _STATUS_ROOM, _NAME_LEAST)
        name = min(max(longest + len(INDENT) + 3, _NAME_LEAST), most)
        return name, _COUNT_WIDTH, max(room - name - _COUNT_WIDTH, 14)

    @_when_built
    def _resized(self) -> None:
        self._show_details()

    @_when_built
    def fit_columns(self) -> None:
        table = self.query_one("#providers", _ProviderRows)
        if table.size.width < 30:
            return
        widths = self._widths()
        if tuple(c.width for c in table.columns.values()) != widths:
            self._fill()

    def _set_up(self) -> list[str]:
        """Your providers: hosted ones first, then model servers."""
        mine = list(dict.fromkeys(e.provider for e in self._selection.entries))
        return sorted(mine, key=lambda p: not _hosted(p))

    def _ordered(self) -> list[ModelSetupPickerProvider]:
        """Yours first; then the ones written for /config, A-Z. The rest of the
        shipped list is added with onex models add, and shows here once it is."""
        mine = self._set_up()
        written = {e.provider for e in _offered()}
        known = {e.provider: e for e in _picker()}
        yours = [
            known.get(p) or ModelSetupPickerProvider(provider=p, label=_label(p))
            for p in mine
        ]
        rest = sorted(
            (known[p] for p in written & known.keys() if p not in mine),
            key=lambda e: e.label.casefold(),
        )
        return [*yours, *rest]

    def _entries_of(self, provider: str) -> list[ModelCatalogEntry]:
        return [e for e in self._selection.entries if e.provider == provider]

    #: The names of the rows shown, by row key.
    _names: dict[str, str]

    def _given(self, provider: str) -> list[GivenModel]:
        return [
            GivenModel(
                e.model_id,
                e.status,
                e.status_reason,
                label=provider_name(e),
                router=is_openrouter_router(e.model_id),
                answered_by=e.router_answered_by,
            )
            for e in self._entries_of(provider)
        ]

    def _row_cells(self, key: str, selected: bool) -> list[object]:
        """Name, models, status. A name too long for its column wraps."""
        name_width = self._widths()[0]
        name = self._names.get(key, "")
        muted = _style("muted")
        if key == _NONE_ROW:
            return self._spanning(name)
        if key.startswith("_"):
            # A heading is the primary colour, bold (2026-12-05).
            weight = _style("primary", "bold") if key == _HEAD_ROW else muted
            return [Text(INDENT + name, style=weight), Text(""), Text("")]
        mine = key in self._set_up()
        server = self._server(key)
        count = ""
        if server is not None:
            models = len(server.models)
            enter = "config_here_pick" if models else "config_here_again"
            does = enter if selected else "config_this_computer"
            count = _say(
                "config_one_model" if models == 1 else "config_models", count=models
            )
        else:
            enter = "config_add_key" if _hosted(key) else "config_add_address"
            does = enter if selected else ""
        status = Text(_say(does) if does else "", style=muted)
        if mine:
            given = self._given(key)
            word, role = provider_state(given, _say)
            status = Text(_say("config_status", status=word), style=_style(role))
            count = (
                _say("config_one_model")
                if len(given) == 1
                else _say("config_models", count=len(given))
            )
        # The tint marks the row (AC25); only the provider's name is bold.
        label = Text(
            "\n".join(INDENT + part for part in self._name_lines(name, name_width)),
            style="bold" if selected else "" if mine or server else muted,
        )
        return [label, Text(count, style=muted), status]

    def _name_lines(self, name: str, width: int) -> list[str]:
        return textwrap.wrap(name, width=width - len(INDENT) - 1) or [""]

    def _span_lines(self, words: str) -> list[str]:
        """``words`` wrapped to the whole row, each line indented."""
        room = sum(self._widths()) - len(INDENT) - 1
        return [INDENT + part for part in textwrap.wrap(words, width=room)] or [""]

    def _spanning(self, words: str) -> list[object]:
        """A sentence across the whole row (A23 item 20, AC132): with no padding
        between the columns, each line is cut at the column edges and reads on."""
        lines = self._span_lines(words)
        cells: list[object] = []
        start = 0
        for width in self._widths():
            part = "\n".join(line[start : start + width] for line in lines)
            cells.append(Text(part, style=_style("muted")))
            start += width
        return cells

    def _rows(self, wanted: str) -> list[tuple[str, str]]:
        """(row key, name): yours, then what can be added, each provider listed
        once and the servers found on this computer first; a search narrows both
        lists, and a server's name also finds the row that adds one by its address."""
        mine = self._set_up()

        def matches(entry: ModelSetupPickerProvider) -> bool:
            said = f"{entry.label} {entry.provider}"
            if wanted and entry.provider == _lazy(_MODEL_SETUP).LOCAL_URL_PROVIDER:
                for kind in _lazy(_SERVERS).server_kinds():
                    said += f" {kind.name} {' '.join(kind.typed)}"
            return wanted in said.casefold()

        shown = [e for e in self._ordered() if matches(e)]
        yours = [(e.provider, e.label) for e in shown if e.provider in mine]
        rest = [
            (_HERE + s.base_url, s.name)
            for s in self._offered_here()
            if wanted in s.name.casefold()
        ]
        rest += [(e.provider, e.label) for e in shown if e.provider not in mine]
        rows = list(yours)
        if not wanted and not yours:
            rows.append((_NONE_ROW, _say("config_none_added")))
        if rest:
            rows.append((_HEAD_ROW, _say("config_available")))
            rows.extend(rest)
        if wanted and not yours and not rest:
            rows.append((_NONE_ROW, _say("config_none_found")))
        return rows

    @staticmethod
    def _spaced(rows: list[tuple[str, str]], spare: int) -> list[tuple[str, str]]:
        """A blank row above the heading and one below it, as far as ``spare`` goes."""
        at = next((i for i, (key, _) in enumerate(rows) if key == _HEAD_ROW), 0)
        if not at or spare < 1:
            return rows
        below = [(_GAP_BELOW, "")] if spare > 1 else []
        return [*rows[:at], (_GAP_ABOVE, ""), rows[at], *below, *rows[at + 1 :]]

    def _lines(self, rows: list[tuple[str, str]]) -> int:
        """The lines ``rows`` take on the screen."""
        return sum(self._tall(key, name) for key, name in rows)

    def _tall(self, key: str, name: str) -> int:
        """The lines a row takes: a long name, or a sentence, wraps."""
        if key == _NONE_ROW:
            return len(self._span_lines(name))
        if key.startswith("_"):
            return 1
        return len(self._name_lines(name, self._widths()[0]))

    def _show_damaged(self) -> bool:
        """A damaged settings file is said in a red panel in place of the list
        (OMN-26620 AC118); True when it is."""
        app = self.app
        sentence = app.settings_damaged if isinstance(app, OnexTui) else None
        self.query_one("#providers-panel", Panel).set_class(bool(sentence), "-damaged")
        self.query_one("#damaged", Static).update(
            Text(sentence or "", style=_style("error"))
        )
        self.query_one("#damaged", Static).display = bool(sentence)
        for selector in ("#provider-search", "#providers", "#details-panel"):
            self.query_one(selector).display = not sentence
        return bool(sentence)

    def _fill(self) -> None:
        """The rows the search leaves; the cursor stays on its provider."""
        if self._show_damaged():
            self._choose_stand(0)
            self._size_list()
            return
        table = self.query_one("#providers", _ProviderRows)
        was = self._row_key()
        wanted = self.query_one("#provider-search", Input).value.strip().casefold()
        rows = self._rows(wanted)
        everything = self._rows("")
        self._choose_stand(self._lines(everything))
        if self._tight and not wanted and self._offered_here():
            # The servers found take the room of the rows that are no provider: "No
            # providers yet" goes first, the heading only when nothing else is left (AC192).
            rows = [row for row in rows if row[0] != _NONE_ROW]
            self._choose_stand(self._lines(rows))
            if self._lines(rows) > self._room():
                rows = [row for row in rows if row[0] != _HEAD_ROW]
        if not wanted:
            rows = self._spaced(rows, self._room() - self._lines(rows))
        self._names = dict(rows)
        table.clear(columns=True)
        widths = self._widths()
        for column, width in zip(("name", "count", "status"), widths, strict=True):
            table.add_column(column, key=column, width=width)
        for key, name in rows:
            tall = self._tall(key, name)
            table.add_row(*self._row_cells(key, False), key=key, height=tall)
        keys = [key for key, _ in rows]
        row = keys.index(was) if was in keys else table.first_row()
        if row is not None:
            table.move_cursor(row=row)
        table.mark_selection()
        total = sum(not k.startswith("_") for k, _ in everything)
        shown = sum(not k.startswith("_") for k in keys)
        panel = self.query_one("#providers-panel", Panel)
        panel.set_note(
            _say("provider_count_shown", shown=shown, total=total)
            if wanted
            else str(len(self._set_up()))
        )
        self._size_list()
        self._show_details()

    def _fill_from_first(self) -> None:
        """The rows again; a bar that nobody moved stays on the first one."""
        table = self.query_one("#providers", _ProviderRows)
        unmoved = table.cursor_row == table.first_row()
        self._fill()
        first = table.first_row()
        if unmoved and first is not None:
            table.move_cursor(row=first)

    def _row_key(self) -> str | None:
        table = self.query_one("#providers", _ProviderRows)
        if not table.row_count:
            return None
        with contextlib.suppress(Exception):
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
            return str(key.value)
        return None

    def current(self) -> str | None:
        """The provider the cursor is on; None for a server found here, as nothing of
        it is stored to test, change or remove."""
        key = self._row_key()
        if key is None or key.startswith(("_", _HERE)):
            return None
        return key

    def _last_check(self, provider: str) -> str | None:
        app = self.app
        if not isinstance(app, OnexTui):
            return None
        usage, mine = app.usage, self._entries_of(provider)
        if not any(e.server_url for e in mine):
            return _when_words(usage.tested_at.get(provider))
        # The provider's newest test can be of a model since removed (AC185).
        tests = [usage.test_of(provider, e.model_id, e.server_url) for e in mine]
        times = [test.tested_at for test in tests if test and test.tested_at]
        return _when_words(max(times, default=None))

    def hint_key(self) -> str:
        provider = self.current()
        server = self._server(self._row_key())
        if server is not None:
            return "hint_config_here" if server.models else "hint_config_here_empty"
        if not provider:
            return "hint_config_none"
        if not self._is_yours(provider):
            return "hint_config_available"
        if not _hosted(provider):
            return "hint_config_local"
        return "hint_config"

    def _show_details(self) -> None:
        if not self.query("#details"):
            return
        self.show_hint()
        shown = self.query_one("#details", Static)
        panel = self.query_one("#details-panel", Panel)
        provider = self.current()
        # The panel less its borders, the padding and the scrollbar.
        width = panel.size.width - 5
        extra: dict[str, int] = {"width": width} if width > 0 else {}
        server = self._server(self._row_key())
        if server is not None:
            panel.border_title = escape(server.name)
            shown.update(
                found_details(
                    server.name,
                    server.base_url,
                    server.models,
                    say=_say,
                    style=_style,
                    **extra,
                )
            )
            self.call_after_refresh(self._say_details_below)
            return
        if provider is None:
            panel.border_title = _say("config_details")
            shown.update(Text(""))
            return
        panel.border_title = escape(_label(provider))
        added = provider in self._set_up()
        shown.update(
            config_details(
                _label(provider),
                self._given(provider) if added else [],
                hosted=_hosted(provider),
                added=added,
                last_check=self._last_check(provider),
                address=self._stored_url(provider) if added else None,
                # A23 item 20: a provider not added yet says how to get its key
                # and where the key goes.
                hint=_hint(provider),
                host=_key_host(provider) if _hosted(provider) else None,
                servers=[e.server_url for e in self._entries_of(provider)]
                if self._stored_url(provider)
                else self._connected_urls(provider),
                say=_say,
                style=_style,
                stored_here=self._stored_here,
                shown_key=self._shown_keys.get(provider),
                **extra,
            )
        )
        self.call_after_refresh(self._say_details_below)

    def _connected_urls(self, provider: str) -> list[str | None]:
        """The addresses of ``provider``'s named connections."""
        return [
            url for owner, _, url in self._selection.connections if owner == provider
        ]

    #: The row the bar was on when the message in the Details was said.
    _said_on: str | None = None

    def _put_note(self, widget: Static, line: Text | str) -> None:
        super()._put_note(widget, line)
        self._said_on = self._row_key() if str(line) else None
        if str(line):  # at the top of the Details, where it is read from
            self.query_one("#details-scroll", VerticalScroll).scroll_home(animate=False)
        self.call_after_refresh(self._size_list)

    def _drop_note(self) -> None:
        """A message goes when the bar moves to another provider, unless something
        still runs or the removal it tells of can be undone."""
        app = self.app
        undo = isinstance(app, OnexTui) and app.can_undo()
        if self._said_on not in (None, self._row_key()) and not (self._busy or undo):
            self._put_note(self.query_one("#note", Static), "")

    def action_refresh(self) -> None:
        if self._busy:
            self._note(_say("still_working"), "warning")
            return
        self._put_note(self.query_one("#note", Static), "")
        self.refresh_selection()
        self.run_worker(self._read_keys(), exclusive=True, group="keys")
        self._look_here()

    @_when_built
    def usage_read(self) -> None:
        self._show_details()

    @on(DataTable.RowHighlighted, "#providers")
    def _highlighted(self) -> None:
        self.query_one("#details-scroll", VerticalScroll).scroll_home(animate=False)
        self._drop_note()
        if self._reading != self._row_key():
            self._read_details(None)
        self._show_details()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "provider-search":
            self._fill()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "provider-search":
            table = self.query_one("#providers", _ProviderRows)
            row = table.first_row()
            if row is not None:
                table.move_cursor(row=row)
                table.focus()

    def on_key(self, event: events.Key) -> None:
        """Typing a name on the table searches it; k, t and x act on the row."""
        search = self.query_one("#provider-search", Input)
        if event.key == "down" and self.focused is search:
            table = self.query_one("#providers", _ProviderRows)
            if table.row_count:
                table.focus()
            event.stop()
            event.prevent_default()
            return
        char = event.character
        if not char or not char.isprintable() or char.isspace():
            return
        if self.focused is not self.query_one("#providers", _ProviderRows):
            return
        if char in ("k", "r", "t", "x", "?"):
            return
        app = self.app
        if char == "u" and isinstance(app, OnexTui) and app.can_undo():
            return  # undoes the removal; any other time it starts a search
        self.open_search()
        search.value += char
        search.cursor_position = len(search.value)
        event.stop()
        event.prevent_default()

    def _stored_url(self, provider: str) -> str | None:
        return next(
            (e.server_url for e in self._entries_of(provider) if e.server_url), None
        )

    @on(DataTable.RowSelected, "#providers")
    def _chosen(self, event: DataTable.RowSelected) -> None:
        """Enter: one of yours opens its models on the Model tab, read with its
        saved key or its server (T6), and a server found on this computer the ones it
        listed (AC190), or it is asked again when it had none; any other asks for its
        key or URL in a window first (T3), then opens them (T5)."""
        event.stop()
        provider = self.current()
        server = self._server(self._row_key())
        if provider is None and server is None:
            return
        if self._busy:
            self._note(_say("still_working"), "warning")
        elif server is not None and server.models:
            local = _lazy(_MODEL_SETUP).LOCAL_URL_PROVIDER
            self._open_models(local, url=server.base_url, tested=server.models)
        elif provider is None:
            self._look_here()
        elif self._is_yours(provider):
            self._open_models(provider, url=self._stored_url(provider))
        else:
            self._ask_key(provider, change=False)

    def _ask_key(self, provider: str, *, change: bool) -> None:
        window = KeyScreen(
            provider, change=change, runner=self._runner, list_models=self._list_models
        )

        def answered(value: str | None) -> None:
            if not value:
                self.query_one("#providers").focus()
            elif change:
                self._store_key(provider, value)
            elif _hosted(provider):
                # Kept in memory, not stored: onex stores a key with the
                # models it is for, and those are ticked on the Model tab.
                self._open_models(
                    provider, key=SecretStr(value), tested=window.tested_catalog
                )
            else:
                self._open_models(
                    provider,
                    url=value,
                    key=window.entered_key,
                    tested=window.tested_catalog,
                )

        self.app.push_screen(window, answered)

    def _store_key(self, provider: str, key: str) -> None:
        """A new key for one of yours, stored with every model it has (T7); the
        key goes on stdin, never on the command line."""
        choice = _new_key_choice(self._selection, provider, key)
        self._run(lambda app: app.apply_setup((choice,), progress=self._note))

    def _open_models(
        self,
        provider: str,
        url: str | None = None,
        key: SecretStr | None = None,
        tested: TestedCatalog | None = None,
    ) -> None:
        app = self.app
        if isinstance(app, OnexTui):
            app.run_worker(
                app.open_add_models(provider, url=url, key=key, tested=tested),
                exclusive=True,
                group="tabs",
            )

    def action_change_key(self) -> None:
        provider = self.current()
        if self._busy or not provider:
            return
        if provider in self._set_up() and _hosted(provider):
            self._ask_key(provider, change=True)
        elif provider in self._set_up():
            self._note(_say("key_none_needed", provider=_label(provider)))
        else:
            self._note(_say("key_not_yours", provider=_label(provider)))

    def _is_yours(self, provider: str | None) -> bool:
        return provider in self._set_up()

    def has_rows(self) -> bool:
        """Only providers of yours fill the room (screen review R1-13)."""
        return bool(self._set_up())

    def _reach_footer(self) -> None:
        super()._reach_footer()
        for rows in self.query(_ProviderRows):
            rows.say_more_below()

    def action_test(self) -> None:
        provider = self.current()
        if not provider or not self._is_yours(provider):
            return
        if self._busy:
            self._note(_say("still_working"), "warning")
            return
        self._note(_say("testing_provider", provider=_label(provider)))
        self._run(
            lambda app: app.test_provider(provider, every=True),
            job="job_testing",
            stoppable=True,
        )

    def action_remove(self) -> None:
        provider = self.current()
        if not provider or not self._is_yours(provider):
            return
        entries = self._entries_of(provider)
        servers = [
            e.server_url for e in entries if e.server_url and not e.connection_id
        ]
        url = servers[0] if len(set(servers)) == 1 else None

        last = _removes_last_runnable(self._selection.entries, entries)
        # The terminal also guards the last *tested* key, even when untested models remain.
        guarded = last or self._last_ready(provider)
        turn_off = last and cast("OnexTui", self.app).delegation_on

        async def remove_confirmed(app: OnexTui) -> Text | str | None:
            if app.delegation_on and not turn_off:
                current = await app.load_selection()
                if not current.complete:
                    return _say("delegation_models_unread")
                if _removes_last_runnable(current.entries, entries):
                    self._selection = current
                    self.action_remove()
                    return None
            return await app.remove_provider(
                provider, url, allow_last=guarded, entries=entries
            )

        def answered(remove: bool | None) -> None:
            if remove:
                self._run(remove_confirmed, job="job_removing")
            else:
                self.query_one("#providers").focus()

        count = len(entries)
        if last:
            question = _say(
                "remove_last_and_stop" if turn_off else "remove_last_question",
                provider=_label(provider),
            )
        elif guarded:
            question = _say("remove_tested_provider", provider=_label(provider))
        else:
            question = _say(
                "remove_question",
                provider=_label(provider),
                models=f"{count} model{'' if count == 1 else 's'}",
            )
        self.app.push_screen(RemoveProviderScreen(question, last=guarded), answered)

    def _last_ready(self, provider: str) -> bool:
        """True when ``provider`` gives the only ready models, or the CLI said
        it is the last one tasks can use (OMN-26620 amendment 15)."""
        app = self.app
        if isinstance(app, OnexTui) and app.last_refused == provider:
            return True
        ready = {e.provider for e in self._selection.entries if e.status == "ready"}
        return ready == {provider}

    def _first_read_shown(self) -> None:
        self._fill_from_first()
        self._empty_note()

    def _empty_note(self) -> None:
        """What to do first, while nothing is set up; a task that waits says so."""
        app = self.app
        if self._selection.entries:
            return
        if isinstance(app, OnexTui) and app.kept_task is not None:
            self._note(_say("providers_task_kept"))
        elif not self._offered_here():
            self._note(_say("providers_empty"))

    def _show_selection(self) -> None:
        # No summary line here: the rows and the Details say it.
        self._fill()
        # A test just run moves Last test (AC72): read what was measured again.
        app = self.app
        if isinstance(app, OnexTui):
            app.read_usage_again()

    def action_cancel(self) -> None:
        self._close()


class SetupScreen(_TabbedScreen[None]):
    """Add models, on the Model tab: one provider's models, read with the key
    just entered on Config, its saved key or its server's URL; tick and save
    (operator 2026-11-26: "when we add api key models fetch in model tab"; then,
    on the first cut with a provider list and key box here, "after enter api
    why this"). Providers and keys are Config's; this screen is only models."""

    TAB = "model"
    HINT = "hint_add_models"
    NOTE = "#note"
    BODY = "#basket"

    CSS = """
    SetupScreen { align: center middle; }
    #form { width: 92%; max-width: 160; height: 92%; border: round $primary; padding: 0 2; background: $panel; }
    #form .summary { display: none; }
    #cfg-head { height: 1; }
    #cfg-title { width: 1fr; }
    #cfg-step { width: auto; color: $text-muted; }
    /* The provider, key and URL this screen reads with: chosen on Config. */
    #state { display: none; }
    #found { height: 1fr; min-height: 3; display: none; margin-top: 1; }
    /* 80x24: the search box takes one row, so the found models keep room. */
    SetupScreen.-short #found #mt-search { height: 1; border: none; padding: 0 1; margin-bottom: 0; }
    #note { color: $text-muted; height: auto; }
    #basket { color: $success; height: auto; }
    #basket.-empty { color: $text-muted; }
    """
    BINDINGS = [
        Binding("escape", "cancel", "Back"),
        Binding("ctrl+s", "save", _say("button_save"), priority=True),
    ]

    def __init__(
        self,
        runner: ProtocolTuiRunner,
        list_models: ListModels | None = None,
        load_index: LoadIndex | None = None,
        read_server: ReadServer | None = None,
        selection: ModelTuiSelection | None = None,
        *,
        provider: str | None = None,
        url: str | None = None,
        key: SecretStr | None = None,
        stored_key: StoredKey | None = None,
        tested: TestedCatalog | None = None,
    ) -> None:
        super().__init__()
        self._runner = runner
        self._selection = selection or ModelTuiSelection()
        self._list_models: ListModels = list_models or _list_and_remember_models
        self._load: LoadIndex = load_index or _default_index
        self._read_server: ReadServer = read_server or _default_read_server
        self._stored_key: StoredKey = stored_key or _stored_key
        self._basket: dict[tuple[str, str | None], ModelTuiSetupChoice] = {}
        self._find_timer: Timer | None = None
        self._loading = False
        # The provider and key or URL a list read is in flight for.
        self._reading: tuple[str, str] | None = None
        self._start = provider
        self._start_url = url
        self._start_key = key
        self._tested_catalog = tested
        # The provider and key or URL the shown model list was read for.
        self._listed: tuple[str, str] | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="form"):
            yield _summary(self._selection)
            with Horizontal(id="cfg-head"):
                yield Static("", id="cfg-title")
                yield Static("", id="cfg-step")
            choices = list(_picker())
            yield from self._state(choices)
            yield Static("", id="note")
            yield ModelTable(
                selectable=True,
                provider_labels=_provider_labels(choices),
                id="found",
                layout="found",
            )
            line = self._selected_line()
            yield Static(
                line, id="basket", classes="-empty" if self._is_empty(line) else ""
            )

    def _state(self, choices: list[ModelSetupPickerProvider]) -> ComposeResult:
        first = self._first(choices)
        with Horizontal(id="state"):
            yield Choice([(e.label, e.provider) for e in choices], first, id="provider")
            yield Input(
                value=(
                    self._start_key.get_secret_value()
                    if self._start_key and first == self._start
                    else ""
                ),
                password=True,
                id="key",
            )
            yield Input(
                value=self._start_url or self._stored_url(first) or "", id="url"
            )
            yield Static("", id="keymark")

    def _first(self, choices: list[ModelSetupPickerProvider]) -> str:
        """The provider asked for; else the first of yours with a saved key,
        whose models read at once; else the first listed."""
        ids = [e.provider for e in choices]
        if self._start is not None and self._start in ids:
            return self._start
        return next((p for p in ids if p in self._set_up() and _hosted(p)), ids[0])

    @staticmethod
    def _is_empty(line: object) -> bool:
        """Nothing set up or chosen yet: the line is muted, not a green success."""
        return str(line) == _say("basket_empty")

    def _paint_basket(self) -> None:
        line = self._basket_line()
        basket = self.query_one("#basket", Static)
        basket.update(line)
        basket.set_class(self._is_empty(line), "-empty")

    def _show_step(self) -> None:
        """How many models are ticked, beside the title; nothing before one is."""
        table = self.query_one("#found", ModelTable)
        count = len(table.ticked) + sum(len(p.models) for p in self._basket.values())
        self.query_one("#cfg-step", Static).update(
            _say("ticked_count", count=count) if count else ""
        )

    #: The key's or server's state from the last list read, for the title.
    _key_word: str | None = None

    def _show_title(self) -> None:
        """Provider · key state · model count, on one line (operator: "Yes")."""
        provider = self._provider()
        title = Text(_label(provider), style=_style("primary", "bold"))
        parts: list[tuple[str, str]] = []
        if self._key_word is not None:
            ok = self._key_word in ("key_valid", "url_valid")
            parts.append((_say(self._key_word), "success" if ok else "warning"))
        elif self._has_saved_key(provider) and not self._value("key"):
            parts.append((_say("saved_key_title"), "muted"))
        count = len(self.query_one("#found", ModelTable).entries)
        if count:
            parts.append((_say("title_models", count=count), "muted"))
        for words, colour in parts:
            title.append(_say("hint_separator"), style=_style("muted"))
            title.append(words, style=_style(colour))
        self.query_one("#cfg-title", Static).update(title)

    def _selected_line(self) -> str:
        """The models ticked or added, each with the model mark; or none yet."""
        chosen: list[str] = []
        for pick in self._basket.values():
            chosen.extend(pick.models)
        if self.is_mounted:
            chosen.extend(
                e.model_id for e in self.query_one("#found", ModelTable).ticked
            )
        names = list(dict.fromkeys(chosen))
        if not names:
            return _say("selected_none")
        mark = _say("model_glyph")
        return _say("selected", models="  ".join(f"{mark} {n}" for n in names))

    def on_mount(self) -> None:
        self.query_one("#found").display = False
        self._show_fields()
        self.query_one("#note", Static).update(self._source_hint())
        self._schedule_find()

    def _provider(self) -> str:
        return self.query_one("#provider", Choice).value

    def _set_up(self) -> set[str]:
        """The providers that already have models set up."""
        return {e.provider for e in self._selection.entries}

    def _has_saved_key(self, provider: str) -> bool:
        """A hosted provider of yours: its key is saved, so none is asked for."""
        return _hosted(provider) and provider in self._set_up()

    def _needs_key(self, provider: str) -> bool:
        return (
            _hosted(provider)
            and not self._has_saved_key(provider)
            and not self._value("key")
        )

    def _source_hint(self) -> str:
        provider = self._provider()
        if self._has_saved_key(provider) and not self._value("key"):
            return _say("saved_key_used", provider=_label(provider))
        return _hint(provider)

    def _stored_url(self, provider: str) -> str | None:
        """The server the user already runs ``provider``'s models on, if any."""
        return next(
            (
                e.server_url
                for e in self._selection.entries
                if e.provider == provider and e.server_url
            ),
            None,
        )

    def _current_line(self) -> str:
        """What is set up already, or that nothing is, before anything is ticked."""
        if not self._selection.entries:
            return _say("basket_empty")
        named = _say(
            "basket_current",
            models=", ".join(
                _on_server(e.model_id, e.server_url) for e in self._selection.entries
            ),
        )
        if len(named) <= tui_design().basket_names_max_chars:
            return named
        per_provider = Counter(e.provider for e in self._selection.entries)
        total = len(self._selection.entries)
        return _say(
            "basket_counted",
            count=f"{total} model{'' if total == 1 else 's'}",
            providers=_say("hint_separator").join(
                f"{_label(p)} {n}" for p, n in per_provider.items()
            ),
        )

    def _as_stored(self, entry: ModelCatalogEntry, url: str) -> ModelCatalogEntry:
        """A found model already set up shows its stored status, not "listed"."""
        stored = next(
            (
                e
                for e in self._selection.entries
                if e.provider == entry.provider
                and e.model_id == entry.model_id
                and (e.server_url is None or e.server_url == _base(url))
            ),
            None,
        )
        if stored is None:
            return entry
        return entry.model_copy(
            update={"status": stored.status, "status_reason": stored.status_reason}
        )

    def _value(self, widget_id: str) -> str:
        return self.query_one(f"#{widget_id}", Input).value.strip()

    def _show_fields(self) -> None:
        provider = self._provider()
        # Held out of sight (#state); each still says which one is in use.
        self.query_one("#key").display = setup_provider_traits().needs_key(provider)
        self.query_one("#url").display = not _hosted(provider)
        self._mark_key(None)

    def _mark_key(self, word: str | None) -> None:
        """The key's state from the list read with it: valid or not accepted."""
        self._key_word = word
        mark = self.query_one("#keymark", Static)
        if word is None:
            mark.update("")
        else:
            colour = "success" if word in ("key_valid", "url_valid") else "warning"
            mark.update(Text(_say(word), style=_style(colour)))
        self._show_title()

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        # A key belongs to the provider it was typed for: never offer it to the next.
        self.query_one("#key", Input).value = ""
        self._show_fields()
        self.query_one("#note", Static).update(self._source_hint())
        self._show_rows([])
        self._schedule_find()

    def _source(self) -> tuple[str, str]:
        """What a model list depends on: the provider and its key or URL; the
        saved key stands in while none is typed (T6)."""
        provider = self._provider()
        if _keyed_server(provider):
            return provider, self._value("url") + "\n" + self._value("key")
        if not _hosted(provider):
            return provider, self._value("url")
        typed = self._value("key")
        if not typed and self._has_saved_key(provider):
            return provider, _SAVED_KEY
        return provider, typed

    def _schedule_find(self) -> None:
        """Fetch the list on its own once the key or URL stops changing."""
        if self._find_timer is not None:
            self._find_timer.stop()
        self._find_timer = self.set_timer(
            tui_design().auto_find_seconds, self._auto_find
        )

    def _auto_find(self) -> None:
        provider, value = self._source()
        if not value or (
            _hosted(provider)
            and value != _SAVED_KEY
            and len(value) < tui_design().min_key_length
        ):
            return
        if (provider, value) in (self._listed, self._reading):
            return  # a late debounce: this list is shown or being read already
        self.run_worker(self._find(), exclusive=True, group="find")

    async def _find(self) -> None:
        note = self.query_one("#note", Static)
        provider = self._provider()
        wanted = self._source()
        note.update(_say("loading", provider=_label(provider)))
        self._loading = True
        self._reading = wanted
        try:
            await self._fetch(note, provider, wanted)
        except NoMatches:  # the user left this tab while the list was loading
            return
        except Exception as error:  # a listing that raised: say so, calmly
            self._problem(error)
            self._mark_key(None)
        finally:
            self._loading = False
            self._reading = None

    async def _key_for(self, provider: str) -> str:
        """The typed key, or the saved one read now; never shown or logged."""
        typed = self._value("key")
        if typed or not self._has_saved_key(provider):
            return typed
        saved = await asyncio.to_thread(self._stored_key, provider)
        return saved.get_secret_value() if saved else ""

    async def _fetch(
        self, note: Static, provider: str, wanted: tuple[str, str]
    ) -> None:
        tested = self._tested_catalog
        if _hosted(provider):
            key = await self._key_for(provider)
            if not key:
                word = (
                    "saved_key_unread" if self._has_saved_key(provider) else "key_first"
                )
                note.update(_say(word, provider=_label(provider)))
                return
            if tested is not None and not isinstance(tested, tuple):
                listing = tested
                index = await asyncio.to_thread(self._load_index)
                if self._list_models is _list_and_remember_models:
                    with contextlib.suppress(OSError):
                        await asyncio.to_thread(
                            _lazy(_CATALOG).remember_provider_listing, listing
                        )
            else:
                listing, index = await asyncio.gather(
                    asyncio.to_thread(self._list_models, provider, key),
                    asyncio.to_thread(self._load_index),
                )
            entries = [_listed_entry(provider, m, index) for m in listing.models]
            message = listing.message
            accepted = listing.outcome == "listed"
            rejected = listing.outcome == "rejected"
            problem = _listing_problem(listing, provider)
        else:
            problem = _say("add_server_unreachable")
            if isinstance(tested, tuple):
                code, message, found = 0, None, list(tested)
                index = await asyncio.to_thread(self._load_index)
            else:
                key = self._value("key") if _keyed_server(provider) else ""
                (code, out, err), index = await asyncio.gather(
                    self._runner.capture(
                        ("models", "discover", "--url", self._value("url"))
                        + (("--api-key",) if key else ())
                        + ("--json",),
                        stdin=key or None,
                    ),
                    asyncio.to_thread(self._load_index),
                )
                message, found = _discovered_models(out or err)
                if not code and not found:  # it answered, and lists nothing (T1-4)
                    problem = _say("add_server_empty")
            said = await asyncio.to_thread(
                _safe_server, self._read_server, self._value("url"), tuple(found)
            )
            entries = [
                _server_entry(provider, model, index, said.get(model))
                for model in found
            ]
            accepted, rejected = not code and bool(found), False
        if self._source() != wanted:  # the key, URL or provider changed meanwhile
            return
        self._tested_catalog = None
        entries = [self._as_stored(e, wanted[1]) for e in entries]
        self._accepted = accepted
        if isinstance(self, ProviderModelsScreen) and not accepted:
            self._show_rows([])
            self._note(
                problem or _say("add_unreachable", provider=_label(provider)),
                "warning",
            )
            return
        table = self.query_one("#found", ModelTable)
        # A late answer for the list already shown keeps the ticks made meanwhile.
        if self._listed != wanted or table.entries != tuple(entries):
            self._show_rows(entries)
            self._listed = wanted
            if entries:
                table.focus_rows()
            else:  # nothing to choose from: the reason belongs on Config
                self.set_focus(None)
        hosted = _hosted(provider)
        if accepted:
            self._mark_key("key_valid" if hosted else "url_valid")
        elif rejected:
            self._mark_key("key_rejected")
        if not entries:
            # A failed key says the plain words for its outcome, never the
            # provider's own text (OMN-26620 Amendment 23, item 5).
            failed_key = hosted and not accepted and problem
            say = failed_key or message or _say("none_found")
        elif len(entries) == 1:
            say = _say("models_found_one")
        else:
            say = _say("models_found", count=len(entries))
        if isinstance(self, ProviderModelsScreen):
            say = self.header_text()
        note.update(say)
        self._show_step()

    def _load_index(self) -> ModelsDevIndex:
        return _safe_index(self._load)

    def _show_rows(self, entries: list[ModelCatalogEntry]) -> None:
        """New results: forget earlier ticks; the table shows only a read list."""
        # the caller that read the list says what it was for
        self._listed = None
        table = self.query_one("#found", ModelTable)
        table.set_ticked(())
        table.set_entries(entries)
        table.display = bool(entries)
        self._show_step()
        self._show_title()
        self._paint_basket()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id in ("key", "url"):
            self._mark_key(None)
            self._schedule_find()

    @on(ModelTable.Ticked)
    def _ticked(self) -> None:
        self._paint_basket()
        self._show_step()

    def _add_current(self) -> bool:
        """Ticked models into the basket. A key typed here goes with them; one
        of yours uses its saved key, so only the models are added (T6)."""
        provider = self._provider()
        table = self.query_one("#found", ModelTable)
        chosen = [entry.model_id for entry in table.ticked]
        if not chosen:
            return False
        key = self._value("key")
        if (
            setup_provider_traits().needs_key(provider)
            and not key
            and not self._has_saved_key(provider)
        ):
            self.query_one("#note", Static).update(
                _say("needs_key", provider=_label(provider))
            )
            return False
        url = None if _hosted(provider) else self._value("url") or None
        # Two servers of one provider are two choices: each keeps its own models.
        earlier = self._basket.get((provider, url))
        models = tuple(dict.fromkeys((*(earlier.models if earlier else ()), *chosen)))
        self._basket[(provider, url)] = ModelTuiSetupChoice(
            provider=provider,
            url=url,
            models=models,
            key=SecretStr(key) if key else None,
        )
        table.set_ticked(())
        self.query_one("#basket", Static).update(self._basket_line())
        self._show_step()
        return True

    def _basket_line(self) -> str:
        """What is added and not yet set up, or what is set up when nothing is."""
        return self._selected_line()

    def action_save(self) -> None:
        """Set up what is ticked or added, here, and stay; refuse with nothing chosen."""
        if self._busy:
            return
        self._add_current()
        if not self._basket:
            warning = tui_design().delegation.nothing_ticked
            # The refusal is the latest word: a find that is pending or still
            # running must not replace it with its own note a moment later.
            if self._find_timer is not None:
                self._find_timer.stop()
            self.workers.cancel_group(self, "find")
            self.query_one("#note", Static).update(
                Text(warning, style=_style("warning"))
            )
            self.app.notify(warning, severity="warning")
            return
        choices = tuple(self._basket.values())

        async def save(app: OnexTui) -> Text | str | None:
            line = await app.apply_setup(choices, progress=self._note)
            if app.setup_ok:  # a failed save keeps the choices for a retry
                self._basket = {}
                if not _hosted(self._provider()):  # ready for another server
                    self.query_one("#url", Input).value = ""
                    self._show_rows([])
            if app.setup_passed:  # a failed test stays in view, with its reason
                # Saved: on to your models, the outcome under them (operator
                # 2026-11-26: "Yes" to "then shows your model list").
                self._saved_outcome = line
                self.set_timer(0.05, self._to_your_models)
            return line

        self._run(save)

    #: What the save said, carried to your model list.
    _saved_outcome: Text | str | None = None

    def _to_your_models(self) -> None:
        if self._busy:  # the save's own read is still landing
            self.set_timer(0.05, self._to_your_models)
            return
        app = self.app
        if not isinstance(app, OnexTui):
            return
        outcome = self._saved_outcome

        async def go() -> None:
            await app.switch_tab("model")
            if outcome is not None and isinstance(app.screen, ModelPickScreen):
                app.screen.outcome(outcome)

        app.tab_pending = "model"
        app.run_worker(go(), exclusive=True, group="tabs")

    def _first_read_shown(self) -> None:
        # What was ticked while the setup was read stays ticked.
        self.query_one("#basket", Static).update(self._basket_line())
        self._show_fields()
        self._schedule_find()  # one of yours now reads with its saved key

    def _show_selection(self) -> None:
        super()._show_selection()
        self.query_one("#found", ModelTable).set_ticked(())
        self.query_one("#basket", Static).update(self._basket_line())

    def action_cancel(self) -> None:
        """Esc: back to the providers on Config; nothing is stored."""
        if self._busy:
            self._note(_say("still_working"), "warning")
            return
        self._leave("config")


class ProviderModelsScreen(SetupScreen):
    """The models step over Providers. All edits are staged until Save."""

    TAB = ""
    HINT = "picker_hint"
    CSS = (
        SetupScreen.CSS
        + """
    /* Amendment 23, item 42: a flat dimmed margin, nothing of the page
       beneath shows through it (black stays black in onex-dark). */
    ProviderModelsScreen { align: center middle; background: $background-darken-1; }
    ProviderModelsScreen #form { width: 96%; max-width: 122; height: 92%; max-height: 34; padding: 1 2; }
    ProviderModelsScreen #picker-head { height: auto; margin-bottom: 1; }
    ProviderModelsScreen #cfg-title { height: 1; width: auto; margin-right: 2; }
    ProviderModelsScreen #picker-head #note { width: 1fr; }
    ProviderModelsScreen.-compact #picker-head { layout: vertical; margin-bottom: 0; }
    ProviderModelsScreen.-compact #picker-head #note { width: 100%; }
    ProviderModelsScreen #note { padding: 0; height: auto; }
    ProviderModelsScreen #note:focus { text-style: underline; }
    ProviderModelsScreen #basket-view { height: auto; max-height: 4; margin-top: 1; }
    ProviderModelsScreen #basket { height: auto; color: $text; }
    ProviderModelsScreen #basket.-empty { color: $text-muted; }
    ProviderModelsScreen #found { margin-top: 1; }
    ProviderModelsScreen.-short #found { margin-top: 0; }
    ProviderModelsScreen.-short #cfg-title { margin-bottom: 0; }
    #picker-buttons { align-horizontal: right; height: 1; margin-top: 1; }
    #picker-buttons Button { height: 1; min-width: 10; border: none; margin-left: 1; }
    """
    )
    BINDINGS = [
        Binding("ctrl+k", "change_key", priority=True, show=False),
        Binding("question_mark", "keys", priority=True, show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(picker=True))

    _accepted = False
    _shown_key: str = ""

    def compose(self) -> ComposeResult:
        provider = self._start
        assert provider is not None
        yield HintLine(_tab_hint(self.HINT))
        with Vertical(id="form") as box:
            box.border_title = (
                _label(provider)
                if provider in self._set_up()
                else _say("key_add_title", provider=_label(provider))
            )
            with Horizontal(id="picker-head"):
                yield Static(_step_rail(provider), id="cfg-title")
                key_line = Static("", id="note")
                key_line.can_focus = self._has_saved_key(provider)
                yield key_line
            yield from self._state(
                [ModelSetupPickerProvider(provider=provider, label=_label(provider))]
            )
            yield ProviderModelTable(local=not _hosted(provider))
            with VerticalScroll(id="basket-view"):
                yield Static("", id="basket")
            with Horizontal(id="picker-buttons"):
                yield Button(_say("button_cancel"), id="picker-cancel")
                yield Button(_say("button_save"), id="picker-save", variant="primary")

    def action_tab(self, step: int) -> None:
        if step > 0:
            self.focus_next()
        else:
            self.focus_previous()

    @on(events.Click, "#note")
    def _click_key_line(self, event: events.Click) -> None:
        key_line = self.query_one("#note", Static)
        if key_line.can_focus:
            event.stop()
            key_line.focus()
            self.action_change_key()

    def action_cancel(self) -> None:
        search = self.query_one("#mt-search", Input)
        if search.value:
            search.value = ""
            self.query_one("#found", ModelTable).focus_rows()
        else:
            self._close()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "picker-save":
            self.action_save()
        else:
            self._close()

    def _original(
        self, selection: ModelTuiSelection | None = None
    ) -> dict[str, ModelCatalogEntry]:
        provider = self._provider()
        url = _base(self._value("url")) if not _hosted(provider) else None
        return {
            entry.model_id: entry
            for entry in (
                selection if selection is not None else self._selection
            ).entries
            if entry.provider == provider
            and (not url or _base(entry.server_url or "") == url)
        }

    async def _key_for(self, provider: str) -> str:
        value = await super()._key_for(provider)
        self._shown_key = cli_config_page.key_hint(value) if value else ""
        return value

    def header_text(self) -> str:
        words = _say(
            "picker_total",
            count=len(self.query_one("#found", ModelTable).entries),
            yours=len(self._original()),
        )
        if self._has_saved_key(self._provider()) and self._shown_key:
            key = _say("add_saved_key", key=self._shown_key)
            return _say("picker_header", key=key, total=words)
        key = _say(
            "picker_key_works" if _hosted(self._provider()) else "picker_address_works"
        )
        return _say("picker_header", key=key, total=words)

    def _show_title(self) -> None:
        self.query_one("#cfg-title", Static).update(
            _step_rail(self._provider(), self._accepted)
        )

    def _paint_basket(self) -> None:
        original = self._original()
        chosen = self.query_one("#found", ModelTable).ticked
        new = [e.model_id for e in chosen if e.model_id not in original]
        retained = len(chosen) - len(new)
        basket = self.query_one("#basket", Static)
        basket.set_class(not chosen, "-empty")
        if new:
            count = _say(
                "picker_changes", yours=retained, count=len(new), names=", ".join(new)
            )
        elif chosen and retained != len(original):  # some were unticked
            count = _say("picker_yours", count=retained)
        elif chosen:  # nothing changed: the header already says how many
            count = ""
        elif original:  # every saved model unticked
            count = _say("picker_nothing")
        else:  # nothing saved, nothing ticked: no change yet (review F2)
            count = ""
        basket.update(Text(count))
        self.query_one("#basket-view").display = bool(count)

    def _show_step(self) -> None:
        self._paint_basket()

    def _show_rows(self, entries: list[ModelCatalogEntry]) -> None:
        table = self.query_one("#found", ProviderModelTable)
        original = self._original()
        by_id = {entry.model_id: entry for entry in entries}
        for model, entry in original.items():
            by_id.setdefault(model, entry)
        saved_keys = [entry_key(by_id[model]) for model in original]
        new_saved = [key for key in saved_keys if key not in table.saved]
        table.saved = set(saved_keys)
        table.set_entries(list(by_id.values()))
        # Discovery may finish after the operator has already unticked a saved row.
        if new_saved:
            table.set_ticked([*(entry_key(e) for e in table.ticked), *new_saved])
        table.display = bool(by_id) or not _hosted(self._provider())
        self._paint_basket()
        self._show_title()

    def on_resize(self) -> None:
        self.set_class(self.app.size.width < 100, "-compact")

    def on_mount(self) -> None:
        # Amendment 23, item 42: a key known to work ticks its steps from
        # the first frame; the list read after it can still untick them.
        self._accepted = self._key_known_to_work()
        self._show_rows([])
        self.call_after_refresh(self._show_initial)

    def _key_known_to_work(self) -> bool:
        """The key window has just proved this key or address, or it is the
        saved one of a provider with a Ready model (its test passed)."""
        tested = self._tested_catalog
        if isinstance(tested, tuple):
            return bool(tested)
        if tested is not None:
            return tested.outcome == "listed"
        provider = self._provider()
        if _hosted(provider) and not self._has_saved_key(provider):
            return False
        return any(e.status == "ready" for e in self._original().values())

    def _show_initial(self) -> None:
        table = self.query_one("#found", ModelTable)
        table.display = bool(table.entries) or not _hosted(self._provider())

    def _problem(self, error: BaseException) -> None:
        self._accepted = False
        self._listed = None
        provider = self._provider()
        self._note(
            _say(
                "add_unreachable" if _hosted(provider) else "add_server_unreachable",
                provider=_label(provider),
            ),
            "warning",
        )

    def action_change_key(self) -> None:
        if _hosted(self._provider()) and not self._busy:
            self._ask_source()

    @on(ProviderModelTable.AddAnotherEndpointChosen)
    def _ask_source(self) -> None:
        if self._busy:
            return
        hosted = _hosted(self._provider())
        window = KeyScreen(
            self._provider(),
            change=False,
            runner=self._runner,
            list_models=self._list_models,
        )

        def answered(value: str | None) -> None:
            if value:
                self._tested_catalog = window.tested_catalog
                self._accepted = False
                self._listed = None
                self.query_one("#key" if hosted else "#url", Input).value = value
                if not hosted and window.entered_key is not None:
                    self.query_one(
                        "#key", Input
                    ).value = window.entered_key.get_secret_value()
                self._show_rows([])
                self._schedule_find()

        self.app.push_screen(window, answered)

    def action_save(self) -> None:
        if self._busy:
            return
        original = self._original()
        chosen = tuple(e.model_id for e in self.query_one("#found", ModelTable).ticked)
        added = tuple(m for m in chosen if m not in original)
        removed = tuple(m for m in original if m not in chosen)
        if (added or self._value("key")) and (
            not self._accepted or self._listed != self._source()
        ):
            self._note(
                _say("add_save_changed" if self._accepted else "add_save_wait"),
                "warning",
            )
            return
        if not added and not removed and not (chosen and self._value("key")):
            self._close()
            return
        self._busy = True
        self._note(_say("add_saving"))
        slow = _slow_job(self, "job_saving", self._note_widget, chip=False)

        async def save_slowly() -> None:
            try:
                await self._prepare_save(added, removed)
            finally:
                slow.stop()

        self.run_worker(save_slowly())

    async def _prepare_save(
        self,
        added: tuple[str, ...],
        removed: tuple[str, ...],
        *,
        asked: str | None = None,
    ) -> None:
        """Apply only the operator's changes to the current saved selection.
        ``asked`` is the question already answered; a different one asks again."""
        app = self.app
        assert isinstance(app, OnexTui)
        try:
            selection = await app.load_selection()
        except Exception:
            self._busy = False
            self._note(_say("add_save_retry"), "warning")
            return
        current = self._original(selection)
        additions = tuple(m for m in added if m not in current)
        removals = tuple(m for m in removed if m in current)
        chosen = tuple(m for m in current if m not in removals) + additions
        ready = {entry_key(e) for e in selection.entries if e.status == "ready"}
        last = bool(ready) and ready.issubset({entry_key(current[m]) for m in removals})
        # AC87: unticking what can still run, with nothing new ticked, also
        # turns delegation off; its question comes before the AC71 one.
        stops = (
            not additions
            and app.delegation_on
            and _removes_last_runnable(
                selection.entries, tuple(current[m] for m in removals)
            )
        )
        question: str | None
        if stops:
            question = (
                _say("remove_last_model_and_stop", model=", ".join(removals))
                if chosen
                else _say("remove_last_and_stop", provider=_label(self._provider()))
            )
        else:
            question = _say("add_last_ready") if last else None
        if question and question != asked:

            def answer(allow: bool | None) -> None:
                if allow:
                    self.run_worker(self._prepare_save(added, removed, asked=question))
                else:
                    self._busy = False

            app.push_screen(RemoveProviderScreen(question, last=True), answer)
            return
        await self._save_changes(chosen, additions, removals, last or stops)

    async def _save_changes(
        self,
        chosen: tuple[str, ...],
        added: tuple[str, ...],
        removed: tuple[str, ...],
        last: bool,
    ) -> None:
        """Add before removing, so replacing the sole model can keep its key."""
        app = self.app
        assert isinstance(app, OnexTui)
        provider = self._provider()
        url = None if _hosted(provider) else self._value("url")
        key = self._value("key")
        models = chosen if key else added
        failures: list[str] = []
        try:
            if models:
                choice = ModelTuiSetupChoice(
                    provider=provider,
                    url=url,
                    models=models,
                    key=SecretStr(key) if key else None,
                )
                argv = choice.models_argv()
                if argv[:2] == ("models", "add"):
                    argv += ("--json",)
                self._note(_say("add_testing_save", models=", ".join(models)))
                code, out, _ = await self._runner.capture(
                    argv, stdin=key + "\n" if key else None
                )
                refused = _not_saved(argv, _json_rows(out))
                if refused:  # nothing was added, so nothing is removed either
                    self._note(refused, "warning")
                    self._accepted = False
                    return
                tested = {
                    str(row["model"]): row.get("status")
                    for row in _json_rows(out)
                    if row.get("model") and row.get("status")
                }
                if code and not tested:
                    self._note(_say("add_save_retry"), "warning")
                    return
                failures.extend(m for m, status in tested.items() if status != "passed")
                if not url:
                    # The add may already report a tested model, including a fallback.
                    remaining = [m for m in models if m not in tested]
                    failures.extend(await self._test_models(provider, remaining))
            # Replacing a key writes the exact chosen list in one operation.
            if removed and not (key and chosen):
                flags: tuple[str, ...] = ("--url", url) if url else ()
                flag = "--model" if chosen or url else "--expect-model"
                flags += tuple(part for m in removed for part in (flag, m))
                if last:
                    flags += ("--allow-last",)
                code, _, _ = await self._runner.capture(
                    ("models", "remove", provider, *flags)
                )
                if code:
                    self._note(_say("add_save_retry"), "warning")
                    self._accepted = False
                    return
            selection = await app.load_selection()
            if (
                removed
                and app.delegation_on
                and selection.complete
                and not models_that_can_run(selection.entries)
            ):
                await app.apply_delegation(
                    ModelTuiDelegationChoice(
                        on=False, commands=tui_design().delegation.disable
                    )
                )
            app.refresh_status_soon()
            app.read_usage_again()
            if failures:
                app.notify(
                    _say("add_failed_test", model=", ".join(failures)),
                    severity="warning",
                )
            if not failures:
                changed = ", ".join((*models, *removed)) or self._provider()
                app.toast(_say("key_saved", models=changed), "success")
            self.dismiss(None)
            if models and not failures and app.kept_task is None:
                app.run_worker(app.switch_tab("model"), group="tabs", exclusive=True)
        except Exception:
            self._accepted = False
            self._note(_say("add_save_retry"), "warning")
        finally:
            self._busy = False

    async def _test_models(self, provider: str, models: list[str]) -> list[str]:
        failed = []
        for model in models:
            code, output, _ = await self._runner.capture(
                ("models", "test", provider, "--model", model, "--json")
            )
            if code or not any(
                row.get("model") == model and row.get("status") == "passed"
                for row in _json_rows(output)
            ):
                failed.append(model)
        return failed


def _json_rows(text: str) -> list[dict[str, object]]:
    """Every JSON object line of a command's stdout."""
    rows: list[dict[str, object]] = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _deployment(provider: str) -> Deployment:
    """A hosted API is cloud; a server the user gives by URL is local."""
    try:
        return "cloud" if _hosted(provider) else "local"
    except Exception:  # a provider the picker does not list runs by URL
        return "local"


class ModelTuiSelection(BaseModel):
    """The models the user selected, in delegation order, as catalogue rows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: tuple[ModelCatalogEntry, ...] = ()
    #: Written in the settings file, while a run asks what is added in onex: only
    #: the Models page shows these (OMN-26620 AC189).
    not_used: tuple[ModelCatalogEntry, ...] = ()
    #: (provider, model) tried first, when one is chosen.
    first: tuple[str, str] | None = None
    #: The server the first model runs on, for a model added by URL.
    first_url: str | None = None
    #: Named connections, as (provider, name, address).
    connections: tuple[tuple[str, str, str], ...] = ()
    #: Providers whose every model comes from a named connection.
    only_connected: tuple[str, ...] = ()
    complete: bool = True
    #: The version of the saved test records this was read from (AC73, AC97).
    tests_stamp: tuple[int, int, int] | None = None

    @property
    def first_entry(self) -> ModelCatalogEntry | None:
        """The configured pick on its saved server, or the first matching legacy row."""
        first = self.first
        if first is None:
            return None
        url = self.first_url
        return next(
            (
                e
                for e in self.entries
                if (e.provider, e.model_id) == first
                and (not url or e.server_url == url)
            ),
            None,
        )


def _failed_its_test(item: Mapping[str, object]) -> bool:
    """Routing's own reading of a local model's last test, asked only of a
    failed one: the check needs the inference stack."""
    last = item.get("last_test")
    if not isinstance(last, Mapping) or last.get("status") != "failed":
        return False
    from omnimarket.handlers.routing.local_byok_route import local_model_test_failed

    return local_model_test_failed(
        str(item["base_url"]), str(item["model"]), last_test=last
    )


def server_models(rows: list[dict[str, object]]) -> dict[str, list[tuple[str, str]]]:
    """Base URL -> (provider, model) for every stored model run on a server by URL."""
    found: dict[str, list[tuple[str, str]]] = {}
    for row in rows:
        on_servers = row.get("local_models")
        if not row.get("set_up") or not isinstance(on_servers, list):
            continue
        for item in on_servers:
            if (
                isinstance(item, dict)
                and item.get("model")
                and item.get("base_url")
                and not item.get("not_used")
                # A failed model's server is left to the re-check, which keeps
                # to its five minutes (AC97 point 7).
                and not _failed_its_test(item)
            ):
                found.setdefault(str(item["base_url"]), []).append(
                    (str(row["provider"]), str(item["model"]))
                )
    return found


def selected_models(
    rows: list[dict[str, object]],
    connections: list[dict[str, object]],
    index: ModelsDevIndex,
    servers: Mapping[tuple[str, str, str], ModelLocalServerDetails] | None = None,
    tests: Sequence[Mapping[str, object]] = (),
) -> ModelTuiSelection:
    """`models list --json` rows and `models connections --json` as one table.

    ``servers`` is what each server said about each model, by (provider,
    model, server URL); a model two servers run is two rows (OMN-23413).
    """
    entries = list(
        _lazy(_CATALOG).stored_entries(
            rows,
            index=index,
            deployment_of=_deployment,
            label_of=_row_label,
            servers=servers,
        )
    )
    chosen = next(
        (r for r in rows if r.get("tried_first") and r.get("first_model")), None
    )
    first = (str(chosen["provider"]), str(chosen["first_model"])) if chosen else None
    first_url = str(chosen["first_url"]) if chosen and chosen.get("first_url") else None
    seen = {entry_key(e) for e in entries}
    listed = {e.provider for e in entries if not e.kept_in}
    named: list[tuple[str, str, str]] = []
    # A result belongs to its own backend. A row without one is matched by the
    # endpoint it was sent to; the oldest rows, with neither, by a provider and
    # model that only one connection has.
    by_backend = {
        (t.get("backend_id"), t.get("model")): t for t in tests if t.get("backend_id")
    }
    by_endpoint = {
        (str(t.get("endpoint")), str(t.get("model"))): t
        for t in tests
        if not t.get("backend_id") and t.get("endpoint")
    }
    owners = Counter(
        (str(connection.get("provider")), model)
        for connection in connections
        if isinstance(models := connection.get("models"), list)
        for model in models
        if isinstance(model, str)
    )
    legacy = {
        (t.get("provider"), t.get("model")): t
        for t in tests
        if not t.get("backend_id") and not t.get("endpoint")
    }
    for connection in connections:
        provider = str(connection.get("provider") or "")
        models = connection.get("models")
        url = str(connection.get("url") or "")
        if connection.get("connection_id"):
            named.append((provider, str(connection["connection_id"]), url))
        for model in models if isinstance(models, list) else ():
            owner = str(connection.get("connection_id") or "")
            proof: Mapping[str, object] = {}
            if owner and url:
                backend = _lazy(_ROWS).connection_backend_id(connection, str(model))
                proof = by_backend.get((backend, model)) or by_endpoint.get(
                    (f"{url}/v1/chat/completions", str(model)), {}
                )
            if not proof and owners[provider, model] == 1:
                proof = legacy.get((provider, model), {})
            status = {"passed": "ready", "failed": "failed"}.get(
                str(proof.get("status")), "untested"
            )
            entry = (
                _lazy(_CATALOG)
                .catalog_entry(
                    provider,
                    str(model),
                    deployment=_deployment(provider),
                    index=index,
                    provider_label=_label(provider),
                    status=status,
                    status_reason=str(proof.get("reason") or "") or None,
                    server_url=url or None,
                )
                .model_copy(update={"connection_id": owner or None})
            )
            key = entry_key(entry)
            if key not in seen:
                entries.append(entry)
                seen.add(key)
    return ModelTuiSelection(
        entries=tuple(e for e in entries if not e.not_used),
        not_used=tuple(e for e in entries if e.not_used),
        first=first,
        first_url=first_url,
        connections=tuple(named),
        only_connected=tuple(sorted({p for p, _, _ in named} - listed)),
    )


class ModelTuiDelegationChoice(BaseModel):
    """Claude Code delegation on or off, and the onex commands that do it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    on: bool
    commands: tuple[tuple[str, ...], ...]
    #: What a successful run says; ``None`` is the plain on or off sentence.
    done: str | None = None


class _Radio(RadioButton):
    """A radio button drawn as one marker, filled or hollow, from the design."""

    DEFAULT_CSS = """
    _Radio { padding: 0; background: transparent; }
    _Radio > .toggle--button { background: transparent; color: $text-muted; }
    _Radio.-on > .toggle--button { color: $primary; }
    _Radio.-selected { background: $boost; }
    """

    @property
    def _button(self) -> Content:
        glyph = _say("radio_on" if self.value else "radio_off")
        return Content.assemble((glyph, self.get_visual_style("toggle--button")))


class Choice(RadioSet):
    """A choice with every option shown and one marked; the TUI has no dropdown.

    Operator 2026-11-13, on a dropdown that showed the chosen mode above a list
    holding it again: "why two?", then "in tui no dropdown at any places,
    instead use radio buttons for visibility". ``value`` is the marked option's
    id, as a Select's was.
    """

    def __init__(
        self, options: list[tuple[str, str]], value: str, *, id: str | None = None
    ) -> None:
        self._ids = [option_id for _, option_id in options]
        #: The marked id. A RadioSet never lets its pressed button be turned off
        #: directly (it turns it back on), so the id is kept here rather than
        #: read from buttons that are mid-change.
        self._value = value if value in self._ids else self._ids[0]
        super().__init__(
            *(
                _Radio(label, value=option_id == self._value, name=option_id)
                for label, option_id in options
            ),
            id=id,
        )

    @property
    def value(self) -> str:
        return self._value

    @value.setter
    def value(self, wanted: str) -> None:
        if wanted not in self._ids:
            raise ValueError(f"{wanted!r} is not one of {self._ids}")
        self._value = wanted
        for button in self.query(RadioButton):
            if button.name == wanted:
                button.value = True  # the RadioSet turns the old one off

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        # A click or a key marked another option; the event goes on to the screen.
        if event.pressed.name:
            self._value = event.pressed.name


class _AgentList(VerticalScroll, can_focus=False):
    """The Delegation tab's agents; the switches take the keyboard, not the
    list, so Up and Down move between switches instead of scrolling."""

    BINDINGS = [
        Binding("down", "screen.field(1)", show=False),
        Binding("up", "screen.field(-1)", show=False),
    ]


class _ClaudeSwitch(ToggleSwitch):
    """Space toggles Claude Code. Enter opens the task advertised in the hint."""

    BINDINGS = [
        Binding("enter", "screen.open_highlighted_task", show=False),
        Binding("right", "screen.focus_models", show=False),
    ]


class _BoxSwitch(_ClaudeSwitch):
    """Claude Code's outlined switch on the single-agent page."""

    BINDINGS = [Binding("down", "screen.focus_recent", show=False)]
    DEFAULT_CSS = "_BoxSwitch { width: 14; height: 3; }"

    def draw(
        self,
        on: bool | None,
        word: str,
        paint: Mapping[str, str],
        *,
        phase: int | None = None,
        toward_on: bool = True,
    ) -> None:
        del paint  # outline only: the theme's role colours
        self.on = on
        self.drawn = switch_box(
            on, word, _say, _style, phase=phase, toward_on=toward_on
        )
        self.update(self.drawn)


class _ModelsLink(Static, can_focus=True):
    BINDINGS = [Binding("enter", "screen.open_models", show=False)]


class _NoteBox(VerticalScroll, can_focus=False):
    """The note, scrolled when the window cannot hold it with a task row."""


class _ClaudePanel(Panel):
    """Page through the words beside the switch, and the note, with the switch
    focused: the switch stays where it is."""

    BINDINGS = [
        Binding("pageup", "page_words(-1)", show=False),
        Binding("pagedown", "page_words(1)", show=False),
    ]

    def action_page_words(self, step: int) -> None:
        for words in self.query("#dsays, #dnote-box"):
            if step < 0:
                words.scroll_page_up(animate=False)
            else:
                words.scroll_page_down(animate=False)


class _RecentTasks(RowBar, OptionList):
    """The recent tasks; Up on the first one goes back to the switch."""

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        """No paging a list with no rows or no height: Textual raises KeyError."""
        if action in ("page_up", "page_down"):
            return bool(self.option_count and self.scrollable_content_region.height)
        return True

    def action_cursor_up(self) -> None:
        if not self.highlighted:
            self.screen.query_one("#dturn", ToggleSwitch).focus()
            return
        super().action_cursor_up()


def _fallback_chain(selection: ModelTuiSelection, order: Sequence[str]) -> list[str]:
    """The model tried first and the next one delegation tries; none under Auto,
    where the order is delegation's for each task.

    ``order`` is delegation's own (``selected_model_routes``): a key whose last
    test failed is not in it, a model not yet tested is. Unread, no next model
    is named.
    """
    first = selection.first
    if first is None:
        return []
    chosen = first[1]
    if not order:
        names = [chosen]
    elif chosen in order:
        names = [chosen, *[m for m in order if m != chosen][:1]]
    else:  # the chosen model is not routed: delegation starts without it
        names = list(order[:2])
    return [name.rsplit("/", 1)[-1] for name in names]


class _HistoryWatch:
    """Calls the page back when the history file changes (OMN-26620).

    The timer is the page's own, so it stops when the page closes.
    """

    def __init__(self, screen: Widget, changed: Callable[[], None]) -> None:
        self._seen = _history_stamp()
        self._changed = changed
        screen.set_interval(_HISTORY_POLL_S, self._look)

    def _look(self) -> None:
        stamp = _history_stamp()
        if stamp != self._seen:
            self._seen = stamp
            self._changed()


#: The widest the Recent tasks title column grows (Amendment 23, item 39).
RECENT_TITLE_MAX = 60
#: The widest model name in Recent tasks; a longer one takes its own line.
RECENT_MODEL_MAX = 28
#: Cells between two columns of Recent tasks (screen review R1-18).
RECENT_GAP = 2


def _recent_grid(model: int, status: int, cost: int) -> Table:
    """Recent tasks' columns: the time, the task with the spare width, then the
    model, the outcome and the cost at their own widths, two cells apart, so
    the row spans the panel (screen review R1-18, 2026-12-06)."""
    grid = Table.grid(expand=True, padding=(0, RECENT_GAP), collapse_padding=True)
    grid.add_column(width=5, no_wrap=True)
    grid.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    grid.add_column(width=max(1, model), no_wrap=True, overflow="ellipsis")
    grid.add_column(width=max(1, status), no_wrap=True)
    grid.add_column(width=max(1, cost), no_wrap=True, justify="right")
    return grid


class DelegationScreen(_TabbedScreen[None]):
    """The agents onex delegates from, each with its own switch (OMN-26688,
    operator 2026-11-26: a picture of an agent list, "do like this", and no
    models here because the Model tab lists them). Claude Code's switch turns
    delegation on and off through its hook (OMN-23413); an agent whose
    integration is in progress switches and is remembered, and sends nothing."""

    CSS = """
    DelegationScreen.-shelled #deleg {
        layout: grid; grid-size: 2 2; grid-columns: 3fr 2fr;
        grid-rows: auto 1fr; padding: 1 0 1 1;
        overflow-y: auto; scrollbar-size-vertical: 1;
    }
    #deleg-models:focus { text-style: underline bold; }
    DelegationScreen #recent-panel { column-span: 2; min-height: 5; }
    #dsingle, #deleg-route, #deleg-components { height: auto; }
    #dsays { width: 1fr; height: auto; margin-left: 2; }
    #deleg-route { margin-top: 1; }
    #deleg-first { width: 1fr; height: auto; }
    #deleg-models { width: auto; margin-left: 1; color: $accent; }
    #recent { height: 1fr; border: none; padding: 0; background: $background; scrollbar-size-vertical: 0; }
    /* A row's own first cell takes the selected row's bar (2026-12-05); the
       panel gives up that cell, so the text stays where it was. */
    #recent > .option-list--option { padding: 0 0 0 1; }
    #recent-empty { padding-left: 1; }
    /* No tasks yet: the panels fit their content and the line is centred
       (screen review R1-13). */
    DelegationScreen.-rowless #deleg { grid-rows: auto auto; }
    DelegationScreen.-rowless #recent-panel { height: auto; min-height: 0; }
    DelegationScreen.-rowless #recent-empty { width: 100%; padding: 0; text-align: center; }
    #recent-head { height: 1; padding-left: 1; }
    /* The highlighted task's answer, under the list when the panel has room
       (operator 2026-12-05); a short window keeps the list alone. */
    #deleg-answer { display: none; height: 1fr; margin-top: 1; border-top: solid $border; padding: 1 0 0 1; scrollbar-size-vertical: 1; }
    #deleg-answer-head { height: auto; }
    #deleg-answer-text { height: auto; }
    DelegationScreen.-answered #recent { height: auto; max-height: 8; }
    DelegationScreen.-answered #deleg-answer { display: block; }
    DelegationScreen.-stacked #deleg-route { margin-top: 0; }
    /* Inset one column like the other pages (Amendment 23, item 39). */
    DelegationScreen.-stacked #deleg { grid-columns: 7fr 3fr; padding: 1 0 1 1; }
    DelegationScreen.-stacked #dsays { margin-left: 1; }
    /* A short window with history: see _fit_tasks. */
    DelegationScreen.-fitted #dsays { overflow-y: auto; scrollbar-size-vertical: 1; }
    DelegationScreen.-fitted #deleg-route { margin-top: 0; }
    #dnote-box { height: auto; overflow-y: auto; scrollbar-size-vertical: 1; }
    #dhead { height: 1; }
    #dtitle { width: 1fr; text-style: bold; color: $foreground; }
    #dcount { width: auto; color: $muted; }
    /* OMN-26688: each switch shows its state; the title line keeps none. */
    #on-state { display: none; }
    #dswitches { display: none; height: 0; }
    /* A thin, quiet scrollbar: the list scrolls on a short window. */
    #agents { height: auto; max-height: 14; scrollbar-size-vertical: 1; scrollbar-color: $border; scrollbar-background: $background; }
    /* One line per agent: its name, then its switch at the right. */
    .agent-row { height: 1; margin: 1 2 0 0; }
    .agent-name { width: 1fr; height: 1; color: $foreground; text-wrap: nowrap; text-overflow: ellipsis; }
    #dlegend { height: 1; color: $muted; }
    .agent-note { height: auto; }
    .hook { height: auto; }
    #claude { height: auto; }
    DelegationScreen.-short .agent-row { margin: 0 2 0 0; }
    #dnote { color: $muted; height: auto; }
    """
    TAB = "delegation"
    NOTE = "#dnote"
    NOTE_FOLDS = True
    #: No models table here (OMN-26688): the agents show while setup is read.
    BODY = ""
    PROBLEM = "problem_delegation"
    BINDINGS = [
        Binding("escape", "cancel", _say("button_cancel")),
        # No Save: a switch applies at once (OMN-26688). ctrl+s stays, not
        # shown, for a state set from code.
        Binding("ctrl+s", "save", _say("button_save"), priority=True, show=False),
        Binding("space", "flip", "Switch", show=False),
    ]

    def __init__(
        self,
        selection: ModelTuiSelection,
        delegation: DelegationState | None = None,
        hooks: dict[str, str] | None = None,
    ) -> None:
        super().__init__()
        self._selection = selection
        #: The state as last read: ``None`` until a read lands, "unknown" when
        #: it failed; neither is drawn as OFF (review 2026-11-15).
        self._saved = delegation
        #: Drawn as it is (OMN-23413, 2026-11-13: hook delegation that was on
        #: once showed off).
        self._enabled = delegation == "hook"
        #: Each hook's installed state, as status read it (OMN-23413).
        self._hooks = dict(hooks or {})
        #: Claude Code's state once the check answers; "checking" until then.
        self._claude_state = "checking"
        self._claude_fix = ""
        #: The state read again disagrees with the switch just made (A23 f3 item 2).
        self._disagrees = False
        #: A switch Claude Code's toggle started is running (OMN-26688).
        self._switching = False
        #: The switch's steps while it runs, [key, state] in order; None when
        #: none show. States: wait, spin, done, fail (operator 2026-12-05).
        self._steps: list[list[str]] | None = None
        self._toward_on = True
        self._frame = 0
        self._motion: Timer | None = None
        self._done_moment = False
        self._done_timer: Timer | None = None
        #: The agents in progress the user switched, as last saved (OMN-26688).
        self._agents = AgentStore.load()

    def _order(self) -> Sequence[str]:
        """Delegation's order as last read."""
        app = self.app
        return app.usage.order if isinstance(app, OnexTui) else ()

    def _single(self) -> bool:
        """Only Claude Code is listed: page 04's one switch and its words."""
        listed = self._listed()
        return len(listed) == 1 and listed[0].live

    def compose(self) -> ComposeResult:
        words = tui_design().delegation
        single = self._single()
        with Container(id="deleg"):
            with _ClaudePanel(_say("deleg_claude_code"), id="claude-panel"):
                with Horizontal(id="dhead"):
                    yield Static(Text(words.title), id="dtitle")
                    yield Static(self._count_text(), id="dcount")
                    yield Static(self._state_text(), id="on-state")
                # The switches hold Claude Code's pending state; its toggle
                # and Space move them.
                with Horizontal(id="dswitches"):
                    saved = self._saved_boxes()
                    for hook in words.hooks:
                        with Horizontal(classes="hook-switch"):
                            yield Switch(value=saved[hook.key], id=f"use-{hook.key}")
                if single:
                    agent = self._listed()[0]
                    with Horizontal(id="dsingle"):
                        yield _BoxSwitch(id="dturn", name=agent.key)
                        with Vertical(id="dsays"):
                            yield Static("", id="dsays-head")
                            steps = Static("", id="dsteps")
                            steps.display = False
                            yield steps
                            yield from self._claude_lines()
                            yield Static("", id="hooks-title")
                else:
                    with _AgentList(id="agents"):
                        yield from self._agent_rows()
                # What the mark on an agent means, said once (operator
                # 2026-11-26).
                legend = Static(
                    Text.assemble(
                        (_say("agent_in_progress_mark"), _style("info")),
                        " = ",
                        _say("agent_in_progress"),
                    ),
                    id="dlegend",
                )
                legend.display = any(not a.live for a in self._listed())
                yield legend
                note = Static("", id="dnote")
                note.display = False
                with _NoteBox(id="dnote-box"):
                    yield note
                with Horizontal(id="deleg-route"):
                    yield Static("", id="deleg-first")
                    yield _ModelsLink(
                        Text(_say("delegation_models_link")), id="deleg-models"
                    )
            with Panel(_say("deleg_today"), id="today-panel"):
                yield Static("", id="today-sum")
            with Panel(_say("delegation_recent_tasks"), id="recent-panel"):
                yield Static(
                    Text(_say("deleg_no_recent"), _style("muted")), id="recent-empty"
                )
                # The column headings, over their columns (Amendment 23, D39c).
                yield Static("", id="recent-head")
                yield _RecentTasks(id="recent", classes=SELECT)
                with VerticalScroll(id="deleg-answer"):
                    yield Static("", id="deleg-answer-head")
                    yield Static("", id="deleg-answer-text")

    #: Room the answer needs under the list: its heading, a gap and 4 lines.
    _ANSWER_LINES = 6

    def _fit_answer(self) -> None:
        """Show the answer under the list only when the panel has room for both."""
        app = self.app
        if not isinstance(app, OnexTui) or not self.query("#recent-panel"):
            return
        panel = self.query_one("#recent-panel")
        listed = min(len(app.usage.recent), 8)
        room = panel.content_size.height
        fits = bool(listed) and room >= listed + self._ANSWER_LINES + 1
        if fits != self.has_class("-answered"):
            self.set_class(fits, "-answered")
        if fits:
            self._show_answer()

    @on(OptionList.OptionHighlighted, "#recent")
    def _answer_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self.has_class("-answered"):
            self._show_answer(event.option_index)

    def _show_answer(self, index: int | None = None) -> None:
        app = self.app
        if not isinstance(app, OnexTui):
            return
        rows = self.query_one("#recent", _RecentTasks)
        at = index if index is not None else rows.highlighted or 0
        if at >= len(app.usage.recent):
            return
        task = app.usage.recent[at]

        async def read() -> None:
            try:
                past = await asyncio.to_thread(read_history)
            except HistoryUnreadableError:
                past = ()
            found = next(
                (p for p in past if (p.at, p.title) == (task.at, task.title)), None
            )
            with contextlib.suppress(NoMatches):
                self._draw_answer(task, found)

        # The function, not read(): a read cancelled before it starts leaves
        # no coroutine behind that was never awaited.
        _: Worker[None] = self.run_worker(read, group="deleg-answer", exclusive=True)

    def _draw_answer(self, task: ModelTuiTask, past: PastTask | None) -> None:
        head = Text()
        head.append(task.title, _style("foreground", "bold"))
        when = f"{task.at.astimezone():%H:%M}" if task.at else ""
        meta = _say("hint_separator").join(
            p for p in (when, task.model.rsplit("/", 1)[-1]) if p
        )
        head.append(f"   {meta}", _style("muted"))
        self.query_one("#deleg-answer-head", Static).update(head)
        answer = past.answer.strip() if past is not None else ""
        self.query_one("#deleg-answer-text", Static).update(
            AnswerMarkdown(_printable(answer), code_theme=_code_colours())
            if answer
            else Text(_say("resume_no_answer"), _style("muted"))
        )

    @on(events.Click, "#deleg-models")
    def action_open_models(self) -> None:
        self._leave("model")

    def action_focus_models(self) -> None:
        self.query_one("#deleg-models").focus()

    def action_focus_recent(self) -> None:
        rows = self.query_one("#recent", _RecentTasks)
        if rows.option_count:
            rows.focus()
        else:
            self.action_focus_models()

    def action_open_highlighted_task(self) -> None:
        rows = self.query_one("#recent", _RecentTasks)
        if rows.option_count:
            self._open_recent_at(rows.highlighted or 0)
        else:
            self.query_one("#dturn", ToggleSwitch).action_press()

    def _agent_rows(self) -> ComposeResult:
        for agent in self._listed():
            with Horizontal(classes="agent-row", id=f"row-{agent.key}"):
                yield Static(self._name_text(agent), classes="agent-name")
                switch = _ClaudeSwitch if agent.live else ToggleSwitch
                yield switch(
                    id="dturn" if agent.live else f"agent-{agent.key}",
                    name=agent.key,
                )
            if agent.live:
                yield from self._claude_lines()

    def _claude_lines(self) -> ComposeResult:
        """Under Claude Code, only when something is wrong: its hook, and
        whether Claude Code is there (OMN-23413)."""
        yield Static("", id="deleg-components")
        for hook in tui_design().delegation.hooks:
            line = Static(
                self._hook_text(hook.key),
                id=f"hook-{hook.key}",
                classes="hook agent-note",
            )
            line.display = self._hook_problem(hook.key)
            yield line
        yield Static(
            Text(_say("claude_checking"), style=_style("muted")),
            id="claude",
            classes="agent-note",
        )
        ready = Static(
            "",
            id="claude-off",
            classes="agent-note",
        )
        ready.display = False
        yield ready

    def on_mount(self) -> None:
        spacing = tui_design().spacing
        grid = self.query_one("#deleg")
        # Textual names the gutter after the divider between the tracks.
        grid.styles.grid_gutter_vertical = spacing.column_gap
        grid.styles.grid_gutter_horizontal = spacing.row_gap
        for panel in grid.query(Panel):
            panel.styles.padding = (spacing.panel_vertical, spacing.panel_horizontal)
        # The task list's rows hold their first cell themselves (the bar's).
        self.query_one("#recent-panel").styles.padding = (
            spacing.panel_vertical,
            spacing.panel_horizontal,
            spacing.panel_vertical,
            spacing.panel_horizontal - 1,
        )
        self.query_one("#dhead").display = not self._single()
        self._stack()
        self._show_turn()
        self._show_tasks()
        self.run_worker(self._check_claude(), group="claude", exclusive=True)
        self.set_interval(_CLAUDE_RECHECK_S, self._recheck_claude)
        _HistoryWatch(self, self._history_changed)
        # What is out of sight is known only once it is laid out, which can be
        # after the focus and the reads that drew the key line.
        self.screen_layout_refresh_signal.subscribe(
            self, lambda _screen: self._laid_out()
        )
        # The switches are drawn in the theme's colours: a new theme redraws them.
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._redraw())
        self.query_one("#dturn", ToggleSwitch).focus(scroll_visible=False)
        if not self.reading:
            self._empty_note()

    def _redraw(self) -> None:
        self._show_turn()
        self._show_tasks()

    def _history_changed(self) -> None:
        if isinstance(self.app, OnexTui):
            self.app.read_usage_again()

    #: Task lines Recent tasks keeps where the window allows, the lines of its
    #: panel around them, and the note lines worth giving up a task line for.
    _TASK_LINES: ClassVar[int] = 2
    _PANEL_LINES: ClassVar[int] = 4
    _NOTE_LINES: ClassVar[int] = 3

    def _put_note(self, widget: Static, line: Text | str) -> None:
        before = str(widget.render())
        super()._put_note(widget, line)
        if str(widget.render()) != before:  # new words are read from the top
            for box in self.query("#dnote-box").results(_NoteBox):
                box.scroll_home(animate=False)
        self._say_claude_once()
        self.call_after_refresh(self._fit_tasks)

    def _say_claude_once(self) -> None:
        """A missing Claude Code is said in one place, beside the switch: a note
        that only repeats it is not drawn (AC95)."""
        for claude in self.query("#claude").results(Static):
            for box in self.query("#dnote-box").results(_NoteBox):
                note = self.query_one("#dnote", Static)
                box.display = not (
                    self._claude_state == "not_installed"
                    and claude.display
                    and str(note.render()) == str(claude.render())
                )

    @_when_built
    def _fit_tasks(self) -> None:
        """Keep the spacing, the switch, the first-model line and a task row
        under Recent tasks on any window: the note and the words beside the
        switch scroll in what is left. With room for all of it, nothing
        changes."""
        if not self.query("#recent"):
            return  # a fit landing as the tab is taken down
        grid = self.query_one("#deleg")
        says = self.query("#dsays")
        panels = list(grid.query("#claude-panel, #today-panel"))
        capped = [*says, *grid.query("#dsingle, #dnote-box"), *panels]
        if not (says and grid.size.height):
            self._unfit(capped)
            return
        note = self.query_one("#dnote")
        box = self.query_one("#dnote-box")
        spacing = tui_design().spacing
        note_lines = note.outer_size.height if note.display and box.display else 0
        route_lines = self.query_one("#deleg-first").outer_size.height or 1
        switch_lines = self.query_one("#dturn").outer_size.height or 3
        # The state's heading is counted whether or not this fit last drew it.
        head = self.query_one("#dsays-head")
        said = says.first().virtual_size.height + (0 if head.display else 1)
        words = max(switch_lines, said)
        # The grid's blank line above and below, and the gap between its rows.
        free = grid.outer_size.height - 2 - spacing.row_gap

        def room(tasks: int) -> int:
            """Lines inside the Claude Code panel."""
            return free - (self._PANEL_LINES + tasks) - self._PANEL_LINES

        # The task rows and their headings (Amendment 23, D39c).
        wanted = self._TASK_LINES + 1 if self.has_class("-has-tasks") else 1
        margin = 0 if self.has_class("-stacked") else 1
        if words + note_lines + margin + route_lines <= room(wanted):
            self._unfit(capped)
            return
        self.add_class("-fitted")
        # An instruction to install Claude Code or sign it in is read whole,
        # not scrolled to (2026-12-05).
        missing = self._claude_state in ("not_installed", *_SIGN_IN_STATES)
        # A running switch's steps too, or the running one scrolls away
        # (R2-2); once it ends they scroll like any words here.
        whole = missing or self._switching
        enough = min(note_lines, self._NOTE_LINES)
        tasks = wanted
        if room(tasks) - (words if whole else switch_lines) - route_lines < enough:
            tasks = 1
        inside = room(tasks) - route_lines
        # Its heading says what the switch already shows: it goes before a line
        # of the instruction does.
        head.display = not (whole and words > inside)
        held = words - (0 if head.display else 1) if whole else switch_lines
        note_room = max(0, min(note_lines, inside - held))
        lines = max(switch_lines, inside - note_room)
        box.styles.max_height = note_room
        for widget in [*says, *grid.query("#dsingle")]:
            widget.styles.max_height = lines
        for panel in panels:
            panel.styles.max_height = room(tasks) + self._PANEL_LINES
        self.call_after_refresh(self.show_hint)

    def _unfit(self, capped: Sequence[Widget]) -> None:
        """Everything at its own height."""
        self.remove_class("-fitted")
        for widget in capped:
            widget.styles.max_height = None
        for head in self.query("#dsays-head"):
            head.display = True
        self.call_after_refresh(self.show_hint)

    #: The key line's words as last drawn.
    _hint_said: str = ""

    def _hint_sentence(self) -> str:
        """The key line, with how to read what is out of sight (W9): Page Down
        pages the words and the note while the keyboard is in their panel."""
        sentence = _say(self.hint_key())
        focused = self.focused
        if (
            focused is not None
            and any(isinstance(w, _ClaudePanel) for w in focused.ancestors)
            and any(
                box.display and box.virtual_size.height > box.size.height > 0
                for box in self.query("#dsays, #dnote-box")
            )
        ):
            separator = _say("hint_separator")
            parts = sentence.split(separator)
            parts.insert(-2, _say("hint_more"))
            sentence = separator.join(parts)
        return sentence

    @_when_built
    def show_hint(self) -> None:
        self._hint_said = self._hint_sentence()
        for line in self.query(HintLine):
            line.update(_hint_text(self._hint_said))

    def _laid_out(self) -> None:
        """Draw the key line again if the layout changed what it should say."""
        if self.query("#dturn") and self._hint_sentence() != self._hint_said:
            self.show_hint()

    def on_resize(self) -> None:
        super().on_resize()
        self._stack()
        self.call_after_refresh(self._resized)

    @_when_built
    def _resized(self) -> None:
        self._show_tasks()

    def _stack(self) -> None:
        self.set_class(self.app.size.width < _STACK_WIDTH, "-stacked")

    @_when_built
    def usage_read(self) -> None:
        self._show_tasks()
        self.show_hint()

    def _show_tasks(self) -> None:
        """Draw the routed model and the figures the usage reader measured."""
        app = self.app
        if not isinstance(app, OnexTui) or not self.query("#recent"):
            return
        self.set_class(bool(app.usage.recent), "-has-tasks")
        self.call_after_refresh(self._fit_tasks)
        self.call_after_refresh(self._fit_answer)
        self._show_first()
        self._show_today(app.usage)
        self._show_recent(app.usage)

    def _show_today(self, usage: ModelTuiUsage) -> None:
        day = usage.days[-1] if usage.days else None
        self.query_one("#today-panel", Panel).set_note(f"{day.day:%A}" if day else "")
        summary = self.query_one("#today-sum", Static)
        handled, kept = usage.handled_today, usage.kept_today
        width = summary.content_size.width
        text = Text()
        if handled is not None and kept is not None:
            counts = [
                _say("delegation_by_models", count=handled),
                _say(
                    "delegation_by_claude",
                    count=kept,
                    outcome=_say("delegation_back_to_claude"),
                ),
            ]
            self._append_pair(text, counts, width)
            if handled + kept and width:
                # Yours in green, Claude's in amber (operator 2026-12-05).
                filled = round(width * handled / (handled + kept))
                text.append("\n")
                text.append(_say("deleg_bar_filled") * filled, _style("success"))
                text.append(
                    _say("deleg_bar_filled") * (width - filled), _style("warning")
                )
        if day is not None:
            saved = (
                _say("deleg_saved_unknown")
                if day.saved_usd is None
                else _say("model_saved", amount=f"${day.saved_usd:.2f}")
            )
            spent = (
                _say("delegation_spent_unknown")
                if day.spent_usd is None
                else _say("delegation_spent", amount=f"${day.spent_usd:.2f}")
            )
            if text:
                text.append("\n" if self.has_class("-stacked") else "\n\n")
            self._append_pair(text, [saved, spent], width)
        if not text:
            app = self.app
            quiet = (
                isinstance(app, OnexTui) and app.usage_was_read and not usage.unreadable
            )
            text = Text(
                _say("usage_no_tasks" if quiet else "config_not_measured"),
                _style("muted"),
            )
        summary.update(text)

    def _show_recent(self, usage: ModelTuiUsage) -> None:
        # The headings are a row over their columns, not on the border.
        self.query_one("#recent-panel", Panel).set_note("")
        head = self.query_one("#recent-head", Static)
        head.display = bool(usage.recent)
        rows = self.query_one("#recent", _RecentTasks)
        at = rows.highlighted or 0
        rows.clear_options()
        self.query_one("#recent-empty").display = not usage.recent
        rows.display = bool(usage.recent)
        names = [task.model.rsplit("/", 1)[-1] for task in usage.recent]
        outcomes = [
            _say(
                "delegation_returned_task"
                if task.returned_to_claude
                else "delegation_done"
                if task.ok
                else "delegation_failed_task"
            )
            for task in usage.recent
        ]
        # "-" under "Cost" for a cost not recorded (Amendment 23, item 39).
        costs = [
            f"${task.cost_usd:.2f}"
            if task.cost_usd is not None
            else _say("delegation_cost_unknown")
            for task in usage.recent
        ]
        heads = [
            _say(key)
            for key in (
                "delegation_head_task",
                "delegation_head_model",
                "delegation_head_status",
                "delegation_cost",
            )
        ]
        status_width = max(
            (cell_len(value) for value in [*outcomes, heads[2]]), default=0
        )
        # As wide as its heading, so a lone "-" sits under "Cost" (item 39).
        cost_width = max(
            (cell_len(value) for value in costs),
            default=0,
        )
        if usage.recent:
            cost_width = max(cost_width, cell_len(_say("delegation_cost")))
        # A row is drawn one cell in from the list's edge (the bar's cell).
        available = (
            rows.scrollable_content_region.width or self.app.size.width - 8
        ) - 1
        # Capped too, so the outcome stands right after it (item AC151).
        model_width = min(
            max(map(cell_len, [*names, heads[1]]), default=0),
            RECENT_MODEL_MAX,
            max(14, available - 5 - status_width - cost_width - 4 - 12),
        )
        # Amended 2026-12-06 (OMN-26620, operator: do all review items, R1-18
        # columns use the panel width): the columns spread across the panel,
        # two cells apart; the task takes the spare width and a task too long
        # for it is cut with an ellipsis.
        heading = _recent_grid(model_width, status_width, cost_width)
        heading.add_row(
            *(Text(word, style=_style("muted", "bold")) for word in ["", *heads])
        )
        head.update(heading if usage.recent else "")
        for task, name, outcome, cost in zip(
            usage.recent, names, outcomes, costs, strict=True
        ):
            own_line = cell_len(name) > model_width
            clock = Text(
                f"{task.at.astimezone():%H:%M}" if task.at else "",
                style=_style("muted"),
            )
            status = Text(
                outcome,
                _style(
                    "warning"
                    if task.returned_to_claude
                    else "success"
                    if task.ok
                    else "error"
                ),
            )
            if own_line:
                last_line = Table.grid(expand=True)
                last_line.add_column(ratio=1)
                last_line.add_column(justify="right")
                last_line.add_row(status, Text(cost))
                rows.add_option(
                    Option(
                        Group(
                            Text.assemble(
                                clock,
                                " ",
                                task.title,
                                no_wrap=True,
                                overflow="ellipsis",
                            ),
                            Text(name, style=_style("muted")),
                            last_line,
                        )
                    )
                )
                continue
            # One line each: a long title is cut with an ellipsis (AC151).
            row = _recent_grid(model_width, status_width, cost_width)
            row.add_row(
                clock,
                Text(task.title, no_wrap=True, overflow="ellipsis"),
                Text(name, style=_style("muted"), no_wrap=True, overflow="ellipsis"),
                status,
                Text(cost),
            )
            rows.add_option(Option(row))
        if usage.recent:
            rows.highlighted = min(at, len(usage.recent) - 1)

    @staticmethod
    def _append_pair(text: Text, pair: list[str], width: int) -> None:
        line = _say("hint_separator").join(pair)
        pieces = [line] if cell_len(line) <= width else pair
        if width:  # wrap here: a no-break space keeps "Claude Code" in one piece
            pieces = [
                "\n".join(textwrap.wrap(piece, width, break_on_hyphens=False)) or piece
                for piece in pieces
            ]
        text.append("\n".join(pieces).replace("\u00a0", " "))

    def _show_first(self) -> None:
        order = self._order()
        first = self.query_one("#deleg-first", Static)
        if not models_that_can_run(self._selection.entries):
            first.update("")
        elif order:
            name = order[0].rsplit("/", 1)[-1]
            ids = set(order) | {e.model_id for e in self._selection.entries}
            if sum(other.rsplit("/", 1)[-1] == name for other in ids) > 1:
                name = order[0]
            first.update(Text(_say("delegation_first", model=name)))
        else:
            first.update(Text(_say("delegation_order_unknown"), _style("muted")))

    def _show_selection(self) -> None:
        # No summary line here: the switch and the panels say it.
        self._show_turn()
        self._show_tasks()

    @on(OptionList.OptionSelected, "#recent")
    def _open_task(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._open_recent_at(event.option_index)

    def _open_recent_at(self, index: int) -> None:
        app = self.app
        if isinstance(app, OnexTui) and index < len(app.usage.recent):
            task = app.usage.recent[index]
            app.resume_open = (task.at, task.title)
            self._leave("resume")

    def on_descendant_focus(self, _event: events.DescendantFocus) -> None:
        self._mark_current()
        self.show_hint()

    def _mark_current(self) -> None:
        """Mark the row whose switch has the keyboard, and no other."""
        focused = self.focused
        for agent in self._listed():
            for row in self.query(f"#row-{agent.key}"):
                current = focused is not None and focused.parent is row
                row.set_class(current, "-current")
                name = row.query_one(".agent-name", Static)
                name.update(self._name_text(agent, selected=current))

    def _first_read_applied(self) -> None:
        super()._first_read_applied()
        with contextlib.suppress(NoMatches):
            self._empty_note()
            self._show_first()
            self._show_turn()

    def _empty_note(self) -> None:
        note = self.query_one("#dnote", Static)
        warning = tui_design().delegation.no_models
        if not models_that_can_run(self._selection.entries):
            self._put_note(note, Text(warning, style=_style("info")))
        elif str(note.render()) == warning:
            self._put_note(note, "")

    @staticmethod
    def _name_text(agent: ModelTuiDelegationAgent, *, selected: bool = False) -> Text:
        """Its name; an agent whose integration is in progress carries the
        mark the bottom line explains."""
        text = Text(prefix(selected) + agent.name)
        if not agent.live:
            text.append(" ")
            text.append(_say("agent_in_progress_mark"), style=_style("info"))
        return text

    def _recheck_claude(self) -> None:
        """While Claude Code waits on the user's sign-in, read it again (OMN-27475)."""
        if self._claude_state in _SIGN_IN_STATES and not self._switching:
            self.run_worker(self._check_claude(), group="claude", exclusive=True)

    async def _check_claude(self) -> None:
        """Fill the Claude Code line: shown only when Claude Code is not ready."""
        state, fix = await cast("OnexTui", self.app).claude_code()
        self._claude_state = state
        self._claude_fix = fix
        line, colour = {
            "ready": (_say("claude_ready"), "success"),
            "installed": (_say("claude_installed"), "info"),
            "signed_out": (_say("claude_signed_out"), "warning"),
            "sign_in_needed": (_say("claude_sign_in_needed"), "warning"),
            "keychain_locked": (_say("claude_keychain_locked"), "warning"),
            "not_installed": (_say("claude_missing"), "warning"),
        }.get(state, (_say("claude_unknown"), "warning"))
        # While Claude Code is only installed, Save adds the plugin (the line says so);
        # the CLI's repair sentence is a developer command, so it goes to the log.
        # Signed out: the line says to sign in, so the CLI's sentence would
        # only repeat it. Every other state keeps the CLI's plain next step
        # (OMN-26617).
        # An onex with no delegation files says so before the switch is pressed,
        # never "Ready to connect" (decision A, 2026-12-02). Read before the
        # hint below is blanked: a fresh install reads "installed" here.
        absent = _delegation_absent(fix)
        # Not installed: the line says how to install it; so does the CLI's.
        if (
            fix
            and state in ("not_installed", "installed", *_SIGN_IN_STATES)
            and not absent
        ):
            _LOG.info("claude code hint hidden: %s", fix)
            fix = ""
        if absent:
            line, colour = fix, "warning"
        rendered = line if not fix or absent else f"{line}\n{fix}"
        shown = self._calm(Text(rendered, style=_style(colour)))
        widget = self.query_one("#claude", Static)
        widget.update(shown)
        widget.display = absent or state not in ("ready", "installed")
        if self.query("#dsays"):  # what is said beside the switch depends on it
            self._show_says(*self._claude_look())
        self._say_claude_once()
        self._show_ready()
        self.call_after_refresh(self._fit_tasks)

    def _ready_words(self) -> tuple[str, str] | None:
        """Under Claude Code: ready, connected, or what is missing, and its colour.

        None while nothing is known yet, and when another line already says it."""
        if self._claude_state not in ("ready", "installed") or self._switching:
            return None
        if _delegation_absent(self._claude_fix):
            return None  # the Claude Code line says it is not in this version
        if self._saved is None:
            return None
        if self._saved == "unknown":
            return None  # the heading says it (screen review R1-06)
        if not models_that_can_run(self._selection.entries):
            return None  # the model warning is already shown below the switch
        plugin = self._claude_state == "ready"
        if not self.any_on():
            # Off with the plugin ready says nothing more than the switch does.
            return None if plugin else ("claude_installed", "info")
        if any(self._hook_problem(h.key) for h in tui_design().delegation.hooks):
            return None
        if not plugin:
            return "claude_no_plugin", "warning"
        if self._hooks.get("plugin") == STATE_ON:
            return None  # the panel already says the plugin is enabled
        # Connected is said only of a hook that was read and is there.
        hooks = tui_design().delegation.hooks
        if self._enabled and any(self._hooks.get(h.key) != "installed" for h in hooks):
            return None if self.reading else ("claude_state_unread", "warning")
        return None  # the panel already says the plugin is enabled

    def _show_ready(self) -> None:
        line = self.query_one("#claude-off", Static)
        found = self._ready_words()
        line.display = found is not None
        if found is not None:
            # Beside the one switch, being ready is plain text, as page 04.
            role = found[1]
            if self._single() and role == "success":
                role = "foreground"
            line.update(Text(_say(found[0]), style=_style(role)))

    @staticmethod
    def _listed() -> list[ModelTuiDelegationAgent]:
        """The agents with a row and a switch of their own."""
        return [a for a in tui_design().delegation.agents if not a.soon]

    def action_flip(self) -> None:
        """Space switches the agent whose switch has the keyboard, and nothing
        else: the Models link and the lists below do not flip delegation."""
        focused = self.focused
        if isinstance(focused, ToggleSwitch) and focused.id != "dturn":
            self._flip_agent(str(focused.name))
            return
        if isinstance(focused, ToggleSwitch):
            self._flip_claude()

    def on_toggle_switch_pressed(self, event: ToggleSwitch.Pressed) -> None:
        if event.switch.id == "dturn":
            self._flip_claude()
        else:
            self._flip_agent(str(event.switch.name))

    def _flip_claude(self) -> None:
        """Claude Code's switch applies at once: on when it is off, otherwise
        off (OMN-26688: no Save)."""
        if self._busy:
            return
        on = not all(self._boxes().values())
        if on and not models_that_can_run(self._selection.entries):
            self._show_ready()
            words = tui_design().delegation
            # Screen review R1-05: space says what to do first.
            self._note(
                words.state_reading
                if self.reading
                else _say("delegation_add_model_first"),
                "info",
            )
            return
        self.set_all(on)
        self._begin_steps(on)
        self._switching = True
        self._show_turn()
        self._run(self._switch, spot=self._no_spot)

    def _no_spot(self) -> Static | None:
        """A switch shows its own motion and steps: no other spinner or chip."""
        return None

    def _begin_steps(self, on: bool) -> None:
        """The real steps of this switch: Claude Code is checked before it is
        turned on, the onex command runs, the new state is read."""
        if self._done_timer is not None:
            self._done_timer.stop()
        keys = (["check"] if on else []) + ["run", "read"]
        self._steps = [[key, "wait"] for key in keys]
        self._steps[0][1] = "spin"
        self._toward_on = on
        self._done_moment = False
        self._frame = 0
        if self._motion is None:
            self._motion = self.set_interval(
                tui_design().spinner.frame_seconds, self._tick_motion
            )

    def _step_to(self, key: str) -> None:
        """The running step is done; ``key`` runs now."""
        if self._steps is None or not self._switching:
            return  # a save from ctrl+s shows no steps (review R2-1)
        for step in self._steps:
            if step[1] == "spin":
                step[1] = STATE_DONE
            if step[0] == key:
                step[1] = "spin"
        self._show_steps()

    def _running_step(self) -> str | None:
        return next((k for k, s in self._steps or () if s == "spin"), None)

    def reading_state(self) -> None:
        """The onex command ran: the new state is being read now (review F4)."""
        if self._running_step() == "run":
            self._step_to("read")

    def _tick_motion(self) -> None:
        self._frame += 1
        if self._switching:
            with contextlib.suppress(NoMatches):
                switch = self.query_one("#dturn", ToggleSwitch)
                on, word = self._claude_look()
                switch.draw(
                    on,
                    word,
                    self.toggle_paint(on),
                    phase=self._frame,
                    toward_on=self._toward_on,
                )
        self._show_steps()

    def _stop_motion(self) -> None:
        if self._motion is not None:
            self._motion.stop()
            self._motion = None

    def _end_steps(self, failed: bool) -> None:
        """A switch that sent nothing shows no steps (the note says why); one
        that landed ticks them all and says so for a moment; otherwise the
        step that was running is marked failed and the steps stay."""
        if self._steps is None:
            return
        if not any(key == "run" and state != "wait" for key, state in self._steps):
            self._steps = None
            return
        landed = (
            not failed
            and self._saved in (STATE_OFF, "hook")
            and (self._saved == "hook") == self._toward_on
        )
        if landed:
            for step in self._steps:
                step[1] = STATE_DONE
            self._done_moment = True
            self._done_timer = self.set_timer(
                tui_design().delegation.done_seconds, self._after_done
            )
            return
        for step in self._steps:
            if step[1] == "spin":
                step[1] = "fail"
        # Steps after the failed one never ran: they go, so none reads as
        # still to come (operator report 2026-12-06).
        failed_at = next(
            (at for at, (_, state) in enumerate(self._steps) if state == "fail"),
            None,
        )
        if failed_at is not None:
            del self._steps[failed_at + 1 :]

    def _after_done(self) -> None:
        self._done_moment = False
        self._steps = None
        self._done_timer = None
        with contextlib.suppress(NoMatches):
            self._show_turn()

    def _show_steps(self) -> None:
        found = self.query("#dsteps")
        if not found:
            return
        widget = found.first(Static)
        widget.display = self._steps is not None
        if self._steps is None:
            return
        glyphs = tui_design().glyphs
        frames = tui_design().spinner.frames
        lines = Text()
        for key, state in self._steps:
            name = (
                f"deleg_step_run_{STATE_ON if self._toward_on else STATE_OFF}"
                if key == "run"
                else f"deleg_step_{key}"
            )
            mark, mark_style, word_style = {
                STATE_DONE: (glyphs.done, "success", "muted"),
                "spin": (frames[self._frame % len(frames)], "primary", "foreground"),
                "wait": (tui_design().delegation.step_waiting, "muted", "muted"),
                "fail": (glyphs.failed, "error", "error"),
            }[state]
            if lines:
                lines.append("\n")
            lines.append(mark, _style(mark_style, "bold"))
            lines.append(" " + _say(name), _style(word_style))
        widget.update(lines)

    def _flip_agent(self, key: str) -> None:
        """An agent whose integration is in progress: its switch moves and is
        remembered; nothing is sent, and the note says so."""
        on = not self._agents.get(key, False)
        self._agents[key] = on
        AgentStore.save(self._agents)
        self._show_agents()
        name = next(a.name for a in tui_design().delegation.agents if a.key == key)
        said = _say("agent_on_note" if on else "agent_off_note", agent=name)
        self._note(said, "info" if on else "muted")

    async def _switch(self, app: OnexTui) -> Text | str | None:
        """Apply the flip; afterwards the toggle shows the state as read, so a
        switch that failed or was refused shows the state it stayed in."""
        outcome: Text | str | None = None
        try:
            outcome = await self._save(app)
            glyphs = tui_design().glyphs
            failed = str(outcome or "").startswith((glyphs.failed, glyphs.warning))
            if self._running_step() == "run" and not failed:
                self._step_to("read")
            # Switching on installs the plugin, so Claude Code reads ready only
            # now: read it again, or the line under the switch calls the plugin
            # missing.
            with contextlib.suppress(NoMatches):  # the user left this tab
                await self._check_claude()
        finally:
            self._switching = False
            self._stop_motion()
            self._sync_switches()
            self._end_steps(str(outcome or "").startswith(tui_design().glyphs.failed))
            self._show_turn()
        return outcome

    def _sync_switches(self) -> None:
        """Each switch to the state as last read."""
        for key, value in self._saved_boxes().items():
            self.query_one(f"#use-{key}", Switch).value = value

    def set_all(self, value: bool) -> None:
        for switch in self.query(".hook-switch Switch").results(Switch):
            switch.value = value

    def any_on(self) -> bool:
        """Whether a switch, as it stands, delegates through its hook."""
        return any(self._boxes().values())

    def _state_text(self) -> Text:
        """ON (a switch delegates) or OFF in words, and "press Save to apply"
        while the switches differ from the saved state (OMN-23413, operator
        2026-11-14). A state not read yet, or whose read failed, is said as
        such, never as OFF (review 2026-11-15)."""
        words = tui_design().delegation
        boxes = self._boxes()
        on = any(boxes.values())
        moved = boxes != self._saved_boxes()
        if not moved and self._saved in (None, "unknown"):
            reading = self._saved is None
            return Text(
                f"{words.glyph_unknown} "
                + (words.state_reading if reading else words.state_unread),
                style=_style("muted" if reading else "warning", "bold"),
            )
        parts: list[tuple[str, str]] = [
            (
                f"{words.glyph_on} {words.state_on}"
                if on
                else f"{words.glyph_off} {words.state_off}",
                _style("success" if on else "muted", "bold"),
            )
        ]
        if moved:
            parts.append(
                (
                    _say("state_pending_part", pending=words.state_pending),
                    _style("warning"),
                )
            )
        return Text.assemble(*parts)

    def _saved_boxes(self) -> dict[str, bool]:
        """Which hooks delegate, as status read them: none while delegation is
        off, and not a paused one."""
        return {
            hook.key: self._enabled and self._hooks.get(hook.key) != "paused"
            for hook in tui_design().delegation.hooks
        }

    def _boxes(self) -> dict[str, bool]:
        """Each hook's switch as it stands, or as composed when not drawn yet."""
        drawn = {
            switch.id: switch.value
            for switch in self.query(".hook-switch Switch").results(Switch)
        }
        saved = self._saved_boxes()
        return {key: drawn.get(f"use-{key}", saved[key]) for key in saved}

    def _hook_text(self, key: str) -> Text:
        """The hook line: its label, then whether Claude Code has the hook."""
        state = self._hooks.get(key)
        unread = (
            "hook_state_unread" if self._saved == "unknown" else "hook_state_unknown"
        )
        word, colour = {
            "installed": ("hook_state_installed", "success"),
            "missing": ("hook_state_missing", "warning"),
            "paused": ("hook_state_paused", "warning"),
        }.get(state or "", (unread, "muted"))
        return Text.assemble(
            (f"{_say('hook_label')}   ", _style("primary", "bold")),
            (_say(word), _style(colour)),
        )

    def _hook_problem(self, key: str) -> bool:
        """The hook's line shows only when something is wrong: delegation is
        on and Claude Code lacks the hook or has it paused (OMN-26688)."""
        return self._enabled and self._hooks.get(key) in ("missing", "paused")

    @_when_built
    def show_state(
        self, delegation: DelegationState | None, hooks: dict[str, str]
    ) -> None:
        """Redraw from status read again: after a Save, when the start-up read
        lands, after a palette command (OMN-23413, review 2026-11-15). A switch
        the user has not moved moves to the state read."""
        untouched = self._boxes() == self._saved_boxes()
        self._saved = delegation
        self._enabled = delegation == "hook"
        self._hooks = dict(hooks)
        if not list(self.query("#on-state")):  # not composed: compose draws it
            return
        for hook in tui_design().delegation.hooks:
            line = self.query_one(f"#hook-{hook.key}", Static)
            line.update(self._hook_text(hook.key))
            line.display = self._hook_problem(hook.key)
        if untouched:
            for key, value in self._saved_boxes().items():
                self.query_one(f"#use-{key}", Switch).value = value
        self.query_one("#on-state", Static).update(self._state_text())
        self._show_turn()

    def on_switch_changed(self, _event: Switch.Changed) -> None:
        self.query_one("#on-state", Static).update(self._state_text())
        self._show_turn()

    def _claude_look(self) -> tuple[bool | None, str]:
        """Claude Code's switch: on or off, or no side and a word while a
        switch runs or the state is not read."""
        if self._switching:
            return None, _say("toggle_switching")
        if self._saved is None:
            return None, _say("toggle_reading")
        if self._saved == "unknown":
            return None, _say("toggle_unread")
        on = self.any_on()
        return on, _say("toggle_on" if on else "toggle_off")

    def toggle_paint(self, on: bool | None) -> dict[str, str]:
        """A switch's colours in the open theme: a green knob and word on a
        dark green track when on; grey otherwise, its knob lighter than its
        word."""
        found = self.app.get_css_variables()
        theme = tui_design().theme

        def colour(name: str) -> str:
            return found.get(name) or str(getattr(theme, name.replace(DASH, "_")))

        # 2026-12-05 (more contrast): the tracks stand out from the page, so
        # the word and knob take whichever of the text colour, white or black
        # reads best on the track.
        track = colour("toggle-on" if on else "toggle-off")
        rule = tui_design().contrast
        ink = best_ink(track, colour("foreground"), rule.light, rule.dark)
        if on:
            return {"track": track, "knob": ink, "ink": ink}
        try:
            knob = Color.parse(ink).blend(Color.parse(track), rule.knob).hex
        except Exception:  # an ANSI colour has no shade to blend
            knob = colour("muted")
        return {"track": track, "knob": knob, "ink": ink}

    def _count_text(self) -> Text:
        """How many agents are switched on, of all listed."""
        agents = self._listed()
        on = int(self._claude_look()[0] is True) + sum(
            self._agents.get(agent.key, False) for agent in agents if not agent.live
        )
        return Text(
            _say("agents_enabled", on=on, total=len(agents)), style=_style("muted")
        )

    def _show_turn(self) -> None:
        """Claude Code's switch shows the state: knob right and green on, left
        and grey off, no knob while a switch runs or the state is not read."""
        # One line, its ends round where the terminal draws them (cli_toggle).
        switch = self.query_one("#dturn", ToggleSwitch)
        on, word = self._claude_look()
        moving = self._switching and self._motion is not None
        switch.draw(
            on,
            word,
            self.toggle_paint(on),
            phase=self._frame if moving else None,
            toward_on=self._toward_on,
        )
        switch.set_class(on is None, "-busy")
        switch.set_class(on is True, "-on")
        switch.set_class(on is False, "-off")
        components = self.query_one("#deleg-components", Static)
        plugin = self._hooks.get("plugin")
        # Operator reports 2026-12-06: a developer's plugin stays on while its
        # switch is off, so a plugin line there would contradict the switch;
        # the words beside the switch say it, as for a customer ("just write
        # plugin"). A customer's plugin is the switch: its line shows only
        # where it says something the switch does not.
        if self._hooks.get("profile") == PROFILE_DEVELOPER:
            components.display = False
            key = ""
        else:
            components.display = plugin in (STATE_ON, STATE_OFF) and (
                on is None or (plugin == STATE_ON) is not on
            )
            key = (
                "delegation_plugin_on"
                if plugin == STATE_ON
                else "delegation_plugin_off"
            )
        if components.display:
            components.update(Text(_say(key)))
        self._show_says(on, word)
        self._show_ready()
        self._show_agents()
        self.show_hint()
        self.call_after_refresh(self._fit_tasks)

    def _show_says(self, on: bool | None, word: str) -> None:
        """Beside the one switch: its state, and the key that changes it."""
        if not self.query("#dsays"):
            return
        colour = "foreground"
        if self._switching:
            head = _say("deleg_turning_on" if self.any_on() else "deleg_turning_off")
        elif on is None and self._saved == "unknown":
            head = _say("deleg_state_unread")  # screen review R1-06
        elif on is None:
            head = f"{_say('deleg_is_unread')} ({word})"
        else:
            head = _say("deleg_is_on" if on else "deleg_is_off")
            if self._done_moment:  # the switch landed: said with a tick
                head = f"{tui_design().glyphs.done} {head}"
                colour = "success"
        self.query_one("#dsays-head", Static).update(Text(head, _style(colour, "bold")))
        self._show_steps()
        about = self.query_one("#hooks-title", Static)
        about.display = (
            on is not None
            and not self._disagrees  # the restart line says it
            # One line for a developer and a customer (operator 2026-12-06).
            # Without Claude Code there is nothing to turn on: only how to get it.
            and (on or self._claude_state != "not_installed")
            and bool(models_that_can_run(self._selection.entries))
        )
        if on is not None:
            about.update(
                Text(
                    _say("delegation_about" if on else "delegation_off_tip"),
                    _style("muted"),
                )
            )

    def has_rows(self) -> bool:
        app = self.app
        return isinstance(app, OnexTui) and bool(app.usage.recent)

    def hint_key(self) -> str:
        state = STATE_ON if self._enabled else STATE_OFF
        app = self.app
        if self.focused is not None and self.focused.id == "deleg-models":
            return "hint_delegation_models"
        tasks = isinstance(app, OnexTui) and bool(app.usage.recent)
        if state == STATE_OFF and not models_that_can_run(self._selection.entries):
            state = "no_models"  # space has nothing to turn on (R1-05)
        return f"hint_delegation_{'tasks_' if tasks else ''}{state}"

    def _show_agents(self) -> None:
        """Each agent in progress as switched, and the count."""
        paint = {True: self.toggle_paint(True), False: self.toggle_paint(False)}
        for agent in self._listed():
            if agent.live:
                continue
            on = self._agents.get(agent.key, False)
            word = _say("toggle_on" if on else "toggle_off")
            self.query_one(f"#agent-{agent.key}", ToggleSwitch).draw(
                on, word, paint[on]
            )
        self.query_one("#dcount", Static).update(self._count_text())

    def action_save(self) -> None:
        """Switch here and stay; the outcome shows on this tab."""
        if self._done_timer is not None:  # a last switch's steps go (R2-1)
            self._done_timer.stop()
            self._done_timer = None
        self._done_moment = False
        self._disagrees = False
        self._steps = None
        self._show_steps()
        if self.any_on() and not models_that_can_run(self._selection.entries):
            self._sync_switches()
            self._show_turn()
            self._note(tui_design().delegation.no_models, "info")
            return
        self._run(self._save)

    async def _save(self, app: OnexTui) -> Text | str | None:
        """Check Claude Code again, then run the switch's commands, or say why
        nothing was sent. Nothing is sent from a state nobody has read, and an
        untouched switch never sends off over a failed read (review 2026-11-15)."""
        words = tui_design().delegation
        boxes = self._boxes()
        on = any(boxes.values())  # both off is delegation off: the hooks go
        touched = boxes != self._saved_boxes()
        unread = self._saved not in (STATE_OFF, "hook")
        if on or unread:  # the tab may be minutes old: ask again, not the cache
            await self._check_claude()
        if self._saved is None:
            return Text(words.save_reading, style=_style("warning"))
        if unread and not touched:
            said = (
                words.save_unread if self._saved == "unknown" else words.save_just_read
            )
            return Text(said, style=_style("warning"))
        if on:
            self._selection = await app.load_selection()
            if not self._selection.complete or not models_that_can_run(
                self._selection.entries
            ):
                self._sync_switches()
                reason = (
                    words.no_models
                    if self._selection.complete
                    else _say("delegation_models_unread")
                )
                return Text(reason, style=_style("warning"))
        if on and self._claude_state == "not_installed":  # the user installs it
            line = str(self.query_one("#claude", Static).render())
            return Text(line, style=_style("warning"))
        self._step_to("run")
        result = await app.apply_delegation(
            ModelTuiDelegationChoice(
                on=on, commands=words.enable if on else words.disable
            )
        )
        # One hook, one switch (OMN-23413 Amendment 14a): on is the hook on.
        said = result.plain if isinstance(result, Text) else str(result or "")
        if said.endswith(_say("delegation_restart_on")) or said.endswith(
            _say("delegation_restart_off")
        ):
            self._disagrees = True  # A23 f3 item 2
            self._show_says(*self._claude_look())
        return result

    def action_cancel(self) -> None:
        self._close()


def _is_route(entry: ModelCatalogEntry, route: tuple[str, str, str]) -> bool:
    """Whether ``route`` (key provider, model id, endpoint) is this model's."""
    provider, model, endpoint = route
    if entry.model_id != model:
        return False
    if provider:
        return entry.provider == provider and not entry.server_url
    if not endpoint or not entry.server_url:
        return True
    return endpoint.startswith(entry.server_url.rstrip("/") + "/")


class RemoveModelScreen(ModalScreen[bool]):
    """The one question before a model is removed (OMN-26620 AC75); Cancel
    holds the keyboard, so Enter on a slip keeps the model."""

    CSS = """
    RemoveModelScreen { align: center middle; background: $background 60%; }
    RemoveModelScreen #rm-box { width: 60; max-width: 90%; height: auto; border: round $warning; border-title-color: $warning; border-title-style: bold; padding: 1 2; background: $background; }
    RemoveModelScreen #rm-question { height: auto; }
    RemoveModelScreen #rm-buttons { height: 1; margin-top: 1; align-horizontal: right; }
    RemoveModelScreen #rm-buttons Button { height: 1; min-width: 10; border: none; margin: 0 0 0 2; }
    """
    BINDINGS = [
        Binding("escape", "keep", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="model"))

    def __init__(self, question: str) -> None:
        super().__init__()
        self._question = question

    def compose(self) -> ComposeResult:
        with Vertical(id="rm-box"):
            yield Static(self._question, id="rm-question")
            with Horizontal(id="rm-buttons"):
                yield Button(_say("button_cancel"), id="rm-cancel")
                yield Button(_say("button_remove"), id="rm-yes")

    def on_mount(self) -> None:
        self.query_one("#rm-box").border_title = _say("model_remove_title")
        self.query_one("#rm-cancel", Button).focus()

    def action_keep(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "rm-yes")


def _recheck_local() -> Sequence[LocalModelRecheck]:
    """Routing's own re-check, imported only when a local test has failed: it
    needs the inference stack, which the app starts without."""
    from omnimarket.inference.local_byok_credential_adapter import (
        local_model_tests_path,
    )

    try:
        recorded = json.loads(local_model_tests_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    if not isinstance(recorded, dict) or not any(
        key.startswith("local:")
        and isinstance(record, dict)
        and record.get("status") == "failed"
        for key, record in recorded.items()
    ):
        return ()
    from omnimarket.handlers.routing.local_byok_route import (
        recheck_failed_local_models,
    )

    return recheck_failed_local_models()


#: How often an open Models page looks at the saved test records, in seconds.
_TESTS_POLL_S = 2.0


def _tests_stamp() -> tuple[int, int, int] | None:
    """Which version of the saved test records is on disk; None with no file."""
    from omnimarket.inference.local_byok_credential_adapter import (
        local_model_tests_path,
    )

    try:
        found = local_model_tests_path().stat()
    except OSError:
        return None
    return found.st_mtime_ns, found.st_size, found.st_ino


class _FoldedText(Static):
    """Text whose values are folded to its width. A width read before the
    layout settles is narrower than the one drawn, so a change of width is
    told to the screen, which folds the values again."""

    class Widened(Message):
        """The width changed, either way."""

    _width = 0

    def on_resize(self, event: events.Resize) -> None:
        if event.size.width != self._width:
            self._width = event.size.width
            self.post_message(self.Widened())


class ModelPickScreen(_TabbedScreen[None]):
    """/model (OMN-26620 AC73-AC75): your models in the order delegation tries
    them, the failing ones skipped, and the Details of the one under the cursor.
    Enter makes a Ready model 1st, T tests its provider, X removes it."""

    TAB = "model"
    NOTE = "#pnote"
    PAIR = "#pick"
    #: The table: the panel's border and padding, and the note's rows under it.
    #: The Details: the border and padding.
    PAIR_INNER: ClassVar[dict[str, int]] = {"#models DataTable": 6, "#model-scroll": 4}

    def _fit_pair(self) -> None:
        """The Details take 30% of the row, never under 39 columns."""
        super()._fit_pair()
        if not self.query(self.PAIR) or not self.query("#hint"):
            return
        row = self.query_one(self.PAIR)
        if not self.has_class("-stacked") and not self.has_class("-empty"):
            details = max(39, round(row.content_size.width * 0.3))
            row.styles.grid_columns = f"1fr {details}"
        # The Details fold their values to the width they now have.
        self.call_after_refresh(self._show_details)

    NOTE_FOLDS = True
    BODY = "#models"
    PROBLEM = "problem_model"

    # Space (AC79): a blank row and two columns inside each panel (the table's
    # own cell padding is one of the two), one column or row between panels.
    CSS = """
    /* Side by side, the two panels fit their content and end on one row (2026-12-05). */
    ModelPickScreen.-shelled #pick { layout: grid; grid-size: 2; grid-columns: 1fr 39; grid-rows: auto; grid-gutter: 0 1; height: auto; padding: 1 0 1 1; overflow: hidden hidden; }
    ModelPickScreen #models-panel { height: 100%; padding: 1 1; }
    ModelPickScreen #model-details { height: 100%; padding: 1 2; }
    ModelPickScreen.-empty #pick { grid-size: 1; grid-columns: 1fr; }
    ModelPickScreen.-stacked #pick { layout: vertical; height: 1fr; overflow: hidden auto; scrollbar-size-vertical: 0; }
    ModelPickScreen.-stacked #models-panel { width: 100%; height: auto; }
    ModelPickScreen.-stacked #model-details { width: 100%; height: auto; margin: 1 0 0 0; }
    ModelPickScreen #models { height: auto; }
    ModelPickScreen #models DataTable { height: auto; background: transparent; scrollbar-size-horizontal: 0; scrollbar-size-vertical: 1; }
    /* Column names are quiet, as every other table's: no band (2026-12-05). */
    ModelPickScreen #models DataTable > .datatable--header, ModelPickScreen #models DataTable > .datatable--header-hover { background: transparent; color: $text-muted; text-style: bold; }
    ModelPickScreen.-stacked #models, ModelPickScreen.-stacked #models DataTable { height: auto; }
    ModelPickScreen.-stacked.-short.-noted #models DataTable { max-height: 8; }
    #pnote { color: $muted; height: auto; padding: 0 1; margin-top: 1; }
    /* The empty state is one centred line (screen review R1-13). */
    ModelPickScreen.-empty #pnote { margin-top: 0; text-align: center; }
    ModelPickScreen.-empty #models, ModelPickScreen.-empty #model-details { display: none; }
    #model-scroll { height: auto; scrollbar-size-vertical: 1; }
    #model-text { height: auto; }
    ModelPickScreen.-stacked #model-scroll { height: auto; }
    /* A short, narrow window (Amendment 23, item 36): no blank rows in Order,
       and the selected model in one line while its Details are below. */
    ModelPickScreen.-stacked.-short #models-panel { padding: 0 1; }
    #model-summary { height: 1; padding: 0 1; margin-top: 1; display: none; }
    """
    BINDINGS = [
        Binding("u", "undo_removal", show=False),
        Binding("escape", "cancel", _say("button_cancel")),
        Binding("t", "test", show=False),
        Binding("x,delete", "remove", show=False),
        Binding("pagedown", "see_details", show=False, priority=True),
        Binding("pageup", "see_list", show=False, priority=True),
        Binding("d", "details", _say("config_details"), show=False),
    ]

    def __init__(
        self,
        selection: ModelTuiSelection,
        runner: ProtocolTuiRunner,
        list_models: ListModels | None = None,
    ) -> None:
        super().__init__()
        self._selection = selection
        self._runner = runner
        self._list_models: ListModels = list_models or _list_and_remember_models
        #: How many models are numbered in the list as drawn.
        self._numbered = 0
        #: The records version a read was last asked for, so one change is one read.
        self._asked_stamp: tuple[int, int, int] | None = None

    def _order(self) -> Sequence[str]:
        """Delegation's order as last read."""
        app = self.app
        return app.usage.order if isinstance(app, OnexTui) else ()

    def compose(self) -> ComposeResult:
        with ScrollableContainer(id="pick", can_focus=False):
            with Panel(_say("models_order"), id="models-panel"):
                yield ModelTable(
                    selectable=False,
                    provider_labels=_provider_labels(_picker()),
                    id="models",
                    layout="page",
                )
                yield Static("", id="model-summary")
                note = Static("", id="pnote")
                note.display = False
                yield note
            with (
                Panel("", id="model-details"),
                VerticalScroll(id="model-scroll", can_focus=False),
            ):
                yield _FoldedText("", id="model-text")

    @on(_FoldedText.Widened)
    def _fold_again(self) -> None:
        self._show_details()

    def _pick(self) -> ModelCatalogEntry | None:
        """The entry chosen to be tried first; a choice kept without its
        server's address names the first server that runs the model."""
        return self._selection.first_entry

    def _ordered(
        self,
    ) -> tuple[
        list[ModelCatalogEntry], list[ModelCatalogEntry], list[ModelCatalogEntry]
    ]:
        """(numbered, working but unnumbered, skipped as not working).

        The numbers are the pick, then delegation's own order
        (``selected_model_routes``). Nothing delegation does not name is
        numbered, so an unread order numbers only the pick. A failed model is
        never numbered: it is listed under Skipped (AC73, AC74), and routing
        leaves it out too (AC97).
        """
        entries = self._selection.entries
        # One of the settings file may be asked whatever its last test said (AC189),
        # so it is never under Skipped; its row still says it is not working.
        failed = [
            e
            for e in entries
            if e.status in ("failed", "unavailable") and not e.kept_in
        ]
        rest = [e for e in entries if e not in failed]
        order = list(self._routes())
        numbered: list[ModelCatalogEntry] = []

        def take(entry: ModelCatalogEntry) -> None:
            numbered.append(entry)
            rest.remove(entry)

        pick = self._pick()
        if pick is not None and pick in rest:
            at = next((r for r in order if _is_route(pick, r)), None)
            if at is not None:
                order.remove(at)
                take(pick)
            elif not order:
                take(pick)
        for route in order:
            found = next((e for e in rest if _is_route(e, route)), None)
            if found is not None:
                take(found)
        return numbered, rest, failed

    def _routes(self) -> tuple[tuple[str, str, str], ...]:
        """Delegation's routes; a reading that gives only ids matches by id."""
        app = self.app
        if isinstance(app, OnexTui) and app.usage.routes:
            return app.usage.routes
        return tuple(("", model, "") for model in self._order())

    def _order_line(self, numbered: Sequence[ModelCatalogEntry]) -> str:
        """Whose order the numbers are, in one line (AC73)."""
        if not numbered:
            kept = [e for e in self._selection.entries if e.kept_in]
            return _say("model_line_file") if len(kept) > 1 else ""
        if self._selection.first is None:
            return _say("model_line_auto")
        if numbered[0] != self._pick():
            return _say("model_line_pick_skipped")
        names = {1: "model_line_pick", 2: "model_line_pick_two"}
        names[3] = "model_line_pick_three"
        return _say(
            names.get(len(numbered), "model_line_pick_more"), last=len(numbered)
        )

    def on_mount(self) -> None:
        table = self.query_one("#models", ModelTable)
        self._stack()
        self._show_page()
        table.query_one("DataTable").focus()
        if not self.reading:
            self._empty_note()
        self.run_worker(self._recheck(), exclusive=True, group="recheck")
        self.set_interval(_TESTS_POLL_S, self._watch_tests)

    def _watch_tests(self) -> None:
        """A test saved since the shown setup was read: read and draw it again,
        as on opening (AC73, AC97). An action or the first read does its own."""
        if self.reading or self._busy or self.app.screen is not self:
            return
        stamp = _tests_stamp()
        if stamp in (self._selection.tests_stamp, self._asked_stamp):
            return
        self._asked_stamp = stamp
        self.refresh_selection()

    async def _recheck(self) -> None:
        """Opening the page asks about failed local models again, by routing's
        own check (AC97 point 7), and shows what changed."""
        app = self.app
        if not isinstance(app, OnexTui):
            return
        try:
            checked = await asyncio.to_thread(app.recheck_local)
            if not checked:
                return
            self._selection = await app.load_selection()
            self._show_selection()
            back = [c.model_id.rsplit("/", 1)[-1] for c in checked if c.back]
            if back and not self._busy:
                said = " ".join(_say("model_back_online", model=name) for name in back)
                self._note(said)
        except Exception as error:  # the page stands as it was read
            _LOG.warning("local models could not be checked again: %r", error)

    def on_resize(self) -> None:
        super().on_resize()
        if self._built:  # before that, on_mount does it
            self._stack()
            if self.query_one("#models", ModelTable).compact != self._compact():
                self._show_page()  # the blank rows come or go (item 36)

    def _stack(self) -> None:
        stacked = self.app.size.width < _STACK_WIDTH
        if stacked != self.has_class("-stacked"):
            self.set_class(stacked, "-stacked")
            self._show_details()

    def _first_read_shown(self) -> None:
        super()._first_read_shown()
        self._empty_note()

    def has_rows(self) -> bool:
        return bool(self._selection.entries)

    def hint_key(self) -> str:
        """No keys that act on rows while there are none (screen review R1-13)."""
        return super().hint_key() if self._selection.entries else "hint_model_none"

    def _empty_note(self) -> None:
        """With no models the page says where they come from, and draws no
        empty table or Details (AC75)."""
        empty = not self._selection.entries
        if empty != self.has_class("-empty"):
            # The pair's columns follow: one column when empty, else Details
            # at their share (review 2026-12-05).
            self.call_after_refresh(self._fit_pair)
        self.set_class(empty, "-empty")
        self.show_hint()
        if empty and self._kept_outcome is None:  # a save's outcome says more
            self._note(_say("model_none"))

    def _show_selection(self) -> None:
        # No summary line here: the rows and the Details say it.
        if not self.query("#models"):
            return  # a read landing as the tab is taken down
        if isinstance(self.app, OnexTui):
            self.app.read_usage_again()  # the order may have changed with it
        self._show_page()
        self._empty_note()

    def _show_page(self) -> None:
        if not self.query("#models"):
            return  # not composed yet, or taken down: nothing to show it in
        numbered, rest, failed = self._ordered()
        not_used = self._selection.not_used
        self._numbered = len(numbered)
        table = self.query_one("#models", ModelTable)
        table.compact = self._compact()
        table.set_page(
            [*numbered, *rest, *failed, *not_used],
            ranks={entry_key(e): n for n, e in enumerate(numbered, start=1)},
            below=[
                ("model_skipped", {entry_key(e) for e in failed}),
                ("model_not_used", {entry_key(e) for e in not_used}),
            ],
            line=self._order_line(numbered),
        )
        self._show_details()

    @_when_built
    def usage_read(self) -> None:
        if self.query("#models"):  # not once the tab is taken down
            self._show_page()  # the order is read with the usage

    def _shown_model(self, entry: ModelCatalogEntry) -> ShownModel:
        app = self.app
        usage = app.usage if isinstance(app, OnexTui) else ModelTuiUsage()
        test = usage.test_of(entry.provider, entry.model_id, entry.server_url)
        price_in, price_out = entry.input_usd_per_million, entry.output_usd_per_million
        if entry.deployment == "local":
            price = where_words([entry.server_url], "model_price_here", _say)
        elif price_in is None or price_out is None:
            price = price_pair(entry)
        else:
            price = _say(
                "model_price_each",
                input=f"${price_in:.2f}",
                output=f"${price_out:.2f}",
            )
        context = (
            _say("model_tokens", context=context_words(entry.context_tokens))
            if entry.context_tokens
            else None
        )
        dot, state, role = row_status(entry)
        tested = test.tested_at if test else None
        if tested is None and entry.status != "untested" and not entry.server_url:
            # Tested, with no record of this model's own: its provider's.
            tested = usage.tested_at.get(entry.provider)
        last = _when_words(tested)
        if last is None and entry.status != "untested":
            last = _say("model_test_unrecorded")
        return ShownModel(
            name=model_title(entry, self._selection.entries),
            provider=entry.provider_label or _label(entry.provider),
            server=urlparse(entry.server_url).netloc if entry.server_url else None,
            status=entry.status,
            reason=entry.status_reason,
            dot=dot,
            state=state,
            role=role,
            your_pick=entry == self._pick(),
            last_test=last,
            context=context,
            price=price,
            kept_in=entry.kept_in,
        )

    def _kept_in_file(self, entry: ModelCatalogEntry) -> bool:
        """Say where a model of the settings file is changed (AC189)."""
        if not entry.kept_in:
            return False
        said = _say("local_kept_edit", model=entry.model_id, file=entry.kept_in)
        self._note(said, "warning")
        return True

    def _compact(self) -> bool:
        """Narrow and short: the Details sit under the list, out of sight."""
        return self.has_class("-stacked") and self.app.size.height < self.SHORT_HEIGHT

    def _summary(self, entry: ModelCatalogEntry) -> RenderableType:
        """The selected model in one line, and that pgdn shows its Details."""
        model = self._shown_model(entry)
        separator = _say("hint_separator")
        more = Text(_say("model_details_more"), _style("muted"))
        summaries = self.query("#model-summary")
        width = (
            summaries.first().content_region.width if summaries else 0
        ) or self.app.size.width - 6
        parts = [_say("model_your_pick")] if model.your_pick else []
        parts += [price_pair(entry), context_words(entry.context_tokens)]
        # A name is never cut (W4): the parts after it go first, from the
        # least important, then the name's provider part.
        for name in (model.name, model.name.rsplit("/", 1)[-1]):
            for keep in range(len(parts), -1, -1):
                line = Text(name, _style("foreground", "bold"), no_wrap=True)
                line.append(separator, _style("muted"))
                line.append(f"{model.dot} {model.state}", _style(model.role))
                for part in parts[:keep]:
                    line.append(separator + part, _style("muted"))
                if line.cell_len + 2 + more.cell_len <= width:
                    row = Table.grid(expand=True, padding=(0, 2))
                    row.add_column(ratio=1, no_wrap=True)
                    row.add_column(justify="right", no_wrap=True)
                    row.add_row(line, more)
                    return row
        return Text(model.name.rsplit("/", 1)[-1], _style("foreground", "bold"))

    def _fit_summary(self) -> None:
        """The summary shows while the Details are cut off below (item 36)."""
        if not (self.query("#model-summary") and self.query("#pick")):
            return
        summary = self.query_one("#model-summary", Static)
        pick = self.query_one("#pick", ScrollableContainer)
        if not getattr(self, "_watching_pick", False):
            self._watching_pick = True  # pgdn details, then pgup list
            self.watch(pick, "scroll_y", lambda _y: self.show_hint(), init=False)
        below = pick.max_scroll_y - (1 if summary.display else 0)
        cut = self.has_class("-stacked") and (below > 0 or self._folded)
        if cut != summary.display:
            summary.display = cut
        self.call_after_refresh(self._fold_details)
        self.show_hint()

    #: The Details sit a whole window below the list (A23 f4, item 2).
    _folded: bool = False
    #: Down was pressed once past the last model of a folded list (A23 f12).
    _past_once: bool = False

    def _fold_details(self) -> None:
        """While the summary line shows, Order reaches the row above the key
        line and the Details start below the fold: no frame is cut, and pgdn
        shows the Details whole (A23 f4, item 2)."""
        if not (self.query("#model-summary") and self.query("#pick")):
            return
        pick = self.query_one("#pick", ScrollableContainer)
        order, details = (
            self.query_one("#models-panel"),
            self.query_one("#model-details"),
        )
        fold = self.query_one("#model-summary").display and self._compact()
        view = pick.scrollable_content_region.height
        if fold and view > 0:
            order.styles.min_height = view
            details.styles.min_height = view - details.styles.margin.top
        elif self._folded:
            order.styles.min_height = details.styles.min_height = None
        self._folded = bool(fold)

    def show_hint(self) -> None:
        sentence = _say(self.hint_key())
        summaries = self.query("#model-summary")
        if summaries and summaries.first().display:
            pick = self.query_one("#pick", ScrollableContainer)
            at_end = pick.scroll_y >= pick.max_scroll_y
            separator = _say("hint_separator")
            # pgdn shows the details here, so it stands where d details was.
            parts = [
                p for p in sentence.split(separator) if p != _say("model_d_details")
            ]
            parts.insert(
                -2, _say("model_list_more" if at_end else "model_details_more")
            )
            sentence = separator.join(parts)
        for line in self.query(HintLine):
            line.update(_hint_text(sentence))

    def _then(self) -> str:
        """What is tried when 1 fails; "" while the order is not read."""
        if not self._order():
            return ""
        names = ("model_then_none", "model_then_one", "model_then_two")
        return _say(names[self._numbered] if self._numbered < 3 else "model_then_three")

    def _show_details(self) -> None:
        if not self.query("#model-text"):
            return
        table = self.query_one("#models", ModelTable)
        shown = self.query_one("#model-text", Static)
        entry = table.current() if table.query("#mt-rows") else None
        if entry is None:
            shown.update("")
            return
        self.query_one("#model-summary", Static).update(self._summary(entry))
        self.call_after_refresh(self._fit_summary)
        model = self._shown_model(entry)
        # The cells the border has for a title: the panel less its corners.
        width = self.app.size.width - 2 if self.has_class("-stacked") else 39
        titled = cell_len(model.name) <= width - 6
        panel = self.query_one("#model-details", Panel)
        panel.border_title = model.name if titled else _say("config_details")
        shown.update(
            model_details(
                model,
                then=self._then(),
                say=_say,
                style=_style,
                named=not titled,
                width=shown.content_size.width,
            )
        )

    def action_test(self) -> None:
        """One real task to each model of the provider under the cursor."""
        entry = self.query_one("#models", ModelTable).current()
        if self._busy or entry is None:
            return
        if entry in self._selection.not_used and self._kept_in_file(entry):
            return
        provider, label = entry.provider, _label(entry.provider)

        self._run(
            lambda app: app.test_models_of(provider), job="job_testing", stoppable=True
        )
        self._note(_say("model_testing", provider=label))

    @on(ModelTable.Chosen)
    def _chosen(self, event: ModelTable.Chosen) -> None:
        """Enter: only a Ready model can be 1st (AC74)."""
        entry = event.entry
        if self._kept_in_file(entry):
            return
        if entry.status != "ready":
            word = (
                "model_failing_first"
                if entry.status in ("failed", "unavailable")
                else "model_test_first"
            )
            name = model_title(entry, self._selection.entries)
            self._note(_say(word, model=name), "warning")
            return
        picked = (entry.provider, entry.model_id, entry.server_url or "")
        self._run(lambda app: app.apply_model(picked))

    def action_details(self) -> None:
        self.query_one("#models", ModelTable).action_details()

    @on(DataTable.RowHighlighted)
    def _moved(self) -> None:
        self._show_details()
        if self.has_class("-stacked"):
            # The page goes back to the list, as far as the cursor row stays in
            # sight: with the summary line (item 36) the list can be taller
            # than the window.
            self.call_after_refresh(self._follow_cursor)

    def _follow_cursor(self) -> None:
        if not (self.query("#pick") and self.query("#models DataTable")):
            return
        pick = self.query_one("#pick", ScrollableContainer)
        rows = self.query_one("#models DataTable", DataTable)
        head = rows.header_height if rows.show_header else 0
        above = sum(r.height for r in rows.ordered_rows[: rows.cursor_row])
        at = (
            rows.region.y
            - pick.region.y
            + int(pick.scroll_y)
            + head
            + above
            - int(rows.scroll_y)
        )
        view = pick.scrollable_content_region.height
        summary = self.query("#model-summary")
        if summary and summary.first().display:
            view -= 2  # the summary and its blank row stay in sight below
        pick.scroll_to(y=max(0, at + 1 - view), animate=False)

    def action_see_details(self) -> None:
        self.query_one("#pick", ScrollableContainer).scroll_end(animate=False)

    def action_see_list(self) -> None:
        self._past_once = False
        self.query_one("#pick", ScrollableContainer).scroll_home(animate=False)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in ("see_details", "see_list"):
            return self.has_class("-stacked")  # side by side, the table pages
        return super().check_action(action, parameters)

    def _put_note(self, widget: Static, line: Text | str) -> None:
        super()._put_note(widget, line)
        # On a short window the list gives the note its rows, so what the page
        # says is never below the fold; the list scrolls to its cursor.
        self.set_class(bool(str(line)), "-noted")
        self.call_after_refresh(self._show_cursor)

    def _show_cursor(self) -> None:
        for rows in self.query("#mt-rows").results(DataTable):
            rows.move_cursor(row=rows.cursor_row, scroll=True)
            rows.scroll_to(y=max(rows.cursor_row - 3, 0), animate=False)

    def past_last_row(self) -> None:
        """Down on the last model of a short window shows the Details below, as
        far as the selected row and the column names stay on screen
        (2026-12-05: scrolled to the end, the whole list went off the top);
        down again shows the rest of them."""
        pick = self.query_one("#pick", ScrollableContainer)
        if self._folded:  # the Details are a whole window below
            # A23 f12: the list stays in view (2026-12-05); down again shows the
            # Details whole, as pgdn does, so no frame is cut part way.
            if self._past_once or pick.scroll_y > 0:
                pick.scroll_end(animate=False)
            self._past_once = True
            return
        rows = self.query_one("#models DataTable", DataTable)
        head = rows.header_height if rows.show_header else 0
        above = sum(r.height for r in rows.ordered_rows[: rows.cursor_row])
        at = (
            rows.region.y
            - pick.region.y
            + int(pick.scroll_y)
            + head
            + above
            - int(rows.scroll_y)
        )
        top = min(int(pick.max_scroll_y), max(0, at - head))
        if top > pick.scroll_y:
            pick.scroll_to(y=top, animate=False)
        else:  # down again: the rest of the Details, by keyboard alone (R8)
            pick.scroll_end(animate=False)

    def outcome(self, line: Text | str) -> None:
        """A save's outcome, from the add-models screen it came from; it
        stays until the next action says something."""
        self._kept_outcome = line
        self._note(line)

    _kept_outcome: Text | str | None = None

    def action_remove(self) -> None:
        """X asks once, Cancel or Remove (AC75). The CLI keeps no key without
        a model, so a key's only model goes with its provider, and the one
        question says so."""
        table = self.query_one("#models", ModelTable)
        entry = table.current()
        if self._busy or entry is None or self._kept_in_file(entry):
            return
        if cast("OnexTui", self.app).delegation_on and _removes_last_runnable(
            self._selection.entries, (entry,)
        ):
            self._confirm_last_model(entry)
            return
        name = model_title(entry, self._selection.entries)
        label = _label(entry.provider)
        kept = [
            e
            for e in self._selection.entries
            if e.provider == entry.provider and not e.server_url
        ]
        whole = not entry.server_url and _hosted(entry.provider) and len(kept) == 1
        app = self.app
        ready = {e.provider for e in self._selection.entries if e.status == "ready"}
        last = whole and (
            ready == {entry.provider}
            or (isinstance(app, OnexTui) and app.last_refused == entry.provider)
        )
        question = _say(
            "model_remove_whole" if whole else "model_remove_question",
            model=name,
            provider=label,
        )
        if last:
            question += " " + _say("model_remove_last")

        async def remove(app: OnexTui) -> Text | str | None:
            if app.delegation_on:
                # Read again: another session may have changed what can run.
                selection = await app.load_selection()
                if not selection.complete:
                    return _say("delegation_models_unread")
                if _removes_last_runnable(selection.entries, (entry,)):
                    self._selection = selection
                    self._confirm_last_model(entry)
                    return None
            return await app.remove_model(entry, whole=whole, last=last)

        def answered(yes: bool | None) -> None:
            if yes:
                self._run(remove, job="job_removing")
            else:
                table.focus_rows()

        self.app.push_screen(RemoveModelScreen(question), answered)

    def _confirm_last_model(self, entry: ModelCatalogEntry) -> None:
        provider = entry.provider
        provider_entries = [
            e for e in self._selection.entries if e.provider == provider
        ]
        # Removing the final model of a key requires removing the provider.
        # A single local model likewise removes only its own server.
        remove_provider = len(provider_entries) == 1 and not entry.connection_id
        if entry.connection_id:
            question = _say("remove_last_model_and_stop", model=entry.model_id)
        elif remove_provider:
            question = _say("remove_last_and_stop", provider=_label(provider))
        else:
            question = _say(
                "remove_last_model_and_stop",
                model=_on_server(entry.model_id, entry.server_url),
            )

        def answered(remove: bool | None) -> None:
            if remove:
                if remove_provider:
                    self._run(
                        lambda app: app.remove_provider(
                            provider,
                            entry.server_url,
                            allow_last=True,
                        )
                    )
                else:
                    self._run(lambda app: app.remove_model(entry))

        self.app.push_screen(
            RemoveProviderScreen(
                question,
                last=True,
                title=None if remove_provider else _say("remove_model_title"),
            ),
            answered,
        )

    def action_cancel(self) -> None:
        self._close()


_DOCKER_ACTIVE = {STATE_RUNNING, DOCKER_STARTING, "paused", "unhealthy"}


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

        app = cast(OnexTui, self.app)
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
        app = cast(OnexTui, self.app)
        rows = await app.docker_state()
        with contextlib.suppress(NoMatches):  # the user left this tab while it was read
            self._show_stack(app, rows)

    def _show_stack(self, app: OnexTui, rows: tuple[tuple[str, str], ...]) -> None:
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
        app = cast(OnexTui, self.app)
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
            app = cast(OnexTui, self.app)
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
            app = cast(OnexTui, self.app)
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
        app = cast(OnexTui, self.app)
        self.app.push_screen(DockerLogScreen(app.docker_log, app.docker_note))

    def action_service_logs(self) -> None:
        self.app.push_screen(StackLogScreen())

    def action_restart_stack(self) -> None:
        self._stack_action("restart")

    def action_remove(self) -> None:
        if self._busy:
            return

        async def ask() -> None:
            if await cast(OnexTui, self.app).push_screen_wait(ResetStackScreen()):
                self._stack_action("reset")

        self.run_worker(ask(), group="docker-ask")

    def _stack_action(self, name: str) -> None:
        """Restart or reset through `onex stack` (AC161), its outcome in onex's words."""
        if self._busy:
            return
        self._busy = True

        async def act() -> None:
            app = cast(OnexTui, self.app)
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


#: How often an open Delegation or Dashboard page looks at the history file.
_HISTORY_POLL_S = 2.0


def _history_stamp() -> tuple[tuple[int, int] | None, ...]:
    """When and how large the history and its write-ahead log were last written."""
    store = history_path()
    stamps: list[tuple[int, int] | None] = []
    for path in (store, store.with_name(f"{store.name}-wal")):
        try:
            found = path.stat()
        except OSError:
            stamps.append(None)
        else:
            stamps.append((found.st_mtime_ns, found.st_size))
    return tuple(stamps)


#: How often the Dashboard page looks for a store update in progress.
_UPDATE_POLL_S = 0.4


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
        return isinstance(app, OnexTui) and bool(app.usage.days)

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
        if dashboard_updating(Path.home() / ".onex"):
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
        if isinstance(self.app, OnexTui):
            self.app.read_usage_again()

    def _read_metering(self) -> None:
        """The figures of `onex metering --json`, so both views agree (AC48)."""
        app = self.app
        if not isinstance(app, OnexTui):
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
        if not isinstance(app, OnexTui) or app.usage.unreadable:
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
        if isinstance(app, OnexTui):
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
        if not isinstance(app, OnexTui) or not self.query("#week-chart"):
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
        if not isinstance(app, OnexTui):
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
        if not isinstance(app, OnexTui):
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
        if isinstance(self.app, OnexTui):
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
        if not isinstance(app, OnexTui):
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
        since = app.usage.dashboard_since if isinstance(app, OnexTui) else None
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

    async def _act(self, app: OnexTui, name: str) -> Text | str | None:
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


def _version() -> str:
    """The installed version of the customer package (names from the design)."""
    for package in tui_design().header.packages:
        try:
            return importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            continue
    return ""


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
    design = tui_design()
    mark = design.wordmark
    found = _version().split("+")[0]
    version = design.header.version.format(version=found) if found else ""
    detail = model or ""
    first, second = design.header.lines
    if not detail:  # nothing known yet: no slot, no separator before the folder
        second = second.replace(design.header.model_slot, "")
    template_room = len(second.format(mark=mark.rows[1], model=detail, folder=""))
    folder = _folder(max(width - template_room - 2, 0))
    text = Text(no_wrap=True, overflow="crop")
    text.append(first.format(mark=mark.rows[0], version=version) + "\n", style="")
    text.append(second.format(mark=mark.rows[1], model=detail, folder=folder))
    text.stylize(_style(mark.style, "bold"), 0, len(mark.rows[0]))
    start = len(first.format(mark=mark.rows[0], version=version)) + 1
    text.stylize(_style(mark.style, "bold"), start, start + len(mark.rows[1]))
    text.stylize(
        _style("muted"),
        len(mark.rows[0]) + 3,
        len(first.format(mark=mark.rows[0], version=version)),
    )
    return text


def _cloud_panel() -> Text:
    """OMN-27629 C4: the newest cloud runs saved here, then the dashboard link.
    The panel is narrow: a long line is cut with an ellipsis, never wrapped."""
    text = Text(no_wrap=True, overflow="ellipsis")
    runs = recent_cloud_runs(limit=3)
    if not runs:
        text.append(_say("dash_cloud_none"), style=_style("muted"))
    for index, run in enumerate(runs):
        if index:
            text.append("\n")
        style = (
            _style("error")
            if run["status"] != _say("resume_ok")
            else _style("foreground")
        )
        text.append(_say("dash_cloud_row", **run), style=style)
    dashboard = run_environment()[1]
    if dashboard:
        text.append("\n")
        text.append(
            _say("dash_cloud_open", host=urlparse(dashboard).netloc or dashboard),
            style=f"{_style('accent')} link {dashboard}",
        )
    return text


def _claude_missing(status: ModelTuiStatus) -> bool:
    return status.hooks.get("claude_code") == "not_installed"


def summary_renderable(status: ModelTuiStatus | None) -> Text:
    """The start screen's two-line status block; always two lines, so nothing jumps."""
    design = tui_design()
    glyphs = design.glyphs
    if status is None or (status.delegation is None and status.models is None):
        return Text(
            f"{glyphs.dot_off} {_say('status_reading')}\n", style=_style("muted")
        )
    on = status.delegation == "hook"
    unknown = status.delegation == "unknown"
    first = Text(no_wrap=True, overflow="crop")
    if _claude_missing(status):
        first.append(
            f"{glyphs.dot_off} {_say('home_claude_missing')}", style=_style("warning")
        )
    elif status.delegation is None:
        first.append(
            f"{glyphs.dot_off} {_say('delegation_reading')}", style=_style("muted")
        )
    elif unknown:
        first.append(
            f"{glyphs.dot_off} {_say('summary_unknown')}", style=_style("warning")
        )
        first.append("   " + _say("summary_unknown_note"), style=_style("muted"))
    else:
        first.append(
            f"{glyphs.dot_on if on else glyphs.dot_off} "
            f"{_say('summary_on' if on else 'summary_off')}",
            style=_style("success" if on else "muted"),
        )
        first.append(
            "   " + _say("summary_on_note" if on else "summary_off_note"),
            style=_style("muted"),
        )
    second = Text(no_wrap=True, overflow="crop")
    if status.models is None and status.problem:
        # OMN-26620 AC115: the setup could not be read: no count, the next step.
        second.append(
            f"{glyphs.warning} {_say('summary_setup_unread')}", style=_style("warning")
        )
    elif status.models:
        if status.ready_models is None:
            second.append(
                _say("home_models_saved", count=status.models), style=_style("muted")
            )
        else:
            ready = status.ready_models
            second.append(
                f"{glyphs.done if ready else glyphs.dot_off} {_say('summary_models', count=ready)}",
                style=_style("success" if ready else "warning"),
            )
        if status.model:
            second.append(
                "   " + _say("start_first", model=status.model), style=_style("muted")
            )
    else:
        second.append(
            f"{glyphs.dot_off} {_say('summary_none')}", style=_style("primary")
        )
        second.append("   " + _say("summary_none_note"), style=_style("muted"))
    return Text("\n").join([first, second])


def tips_visible(launch_count: int = 0) -> bool:
    """Whether the full tips show: only on the first launch (OMN-26620 AC2)."""
    try:
        return int(launch_count) == 0
    except (TypeError, ValueError):
        return True


def icon(name: str) -> str:
    """An icon's glyph: Unicode by default, Nerd Font or ASCII when the design says
    so (AC6); empty when the design has no icon of that name."""
    icons = tui_design().icons
    spec = icons.glyphs.get(name)
    if spec is None:
        return ""
    return spec.shown(icons.mode)


#: Calls that put their first argument on the screen as it is written (AC8).
_DISPLAY_CALLS: frozenset[str] = frozenset(
    {
        "Text",
        "append",
        "update",
        "Static",
        "assemble",
        "_write",
        "_note",
    }
)


def _shown_words(call: ast.Call) -> list[str]:
    """The written parts of what a display call puts on screen that hold a word."""
    name = ""
    if isinstance(call.func, ast.Attribute):
        name = call.func.attr
    elif isinstance(call.func, ast.Name):
        name = call.func.id
    if name not in _DISPLAY_CALLS:
        return []
    args = call.args if name == "assemble" else call.args[:1]
    parts: list[ast.expr] = []
    for arg in args:
        if isinstance(arg, ast.Tuple) and arg.elts:
            arg = arg.elts[0]
        if isinstance(arg, ast.JoinedStr):
            parts.extend(arg.values)
        else:
            parts.append(arg)
    words: list[str] = []
    for part in parts:
        if (
            isinstance(part, ast.Constant)
            and isinstance(part.value, str)
            and re.search(r"[a-z]{2,}", part.value)
        ):
            words.append(part.value)
    return words


def literal_scan(source: str) -> list[str]:
    """AC27/AC8 scan: literals in code that must live in tui_design.yaml: a
    #rrggbb colour, an upper-case word, a glyph (any non-ASCII character but a
    space, outside docstrings) and a word handed straight to the screen."""
    found = re.findall(r"#[0-9a-fA-F]{6}", source)
    found += re.findall(r"""['\"]([A-Z][A-Z0-9]{5,})['\"]""", source)
    tree = ast.parse(source)
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(
                node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            )
            and node.body
            and isinstance(node.body[0], ast.Expr)
        ):
            docstrings.add(id(node.body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            found += _shown_words(node)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and any(not c.isascii() and not c.isspace() for c in node.value)
        ):
            found.append(node.value)
    return found


class ThemeStore:
    """Persisted theme choice (OMN-26620 AC5): the file is the only copy."""

    _path = Path.home() / ".cache" / "onex-tui-theme"

    @classmethod
    def save(cls, theme: str) -> bool:
        """Write the choice for the next start; False when it could not be written."""
        try:
            cls._path.parent.mkdir(parents=True, exist_ok=True)
            cls._path.write_text(theme, encoding="utf-8")
        except OSError:
            _LOG.warning("could not remember the theme", exc_info=True)
            return False
        return True

    @classmethod
    def load(cls) -> str | None:
        try:
            value = cls._path.read_text(encoding="utf-8").strip()
            return value or None
        except (FileNotFoundError, OSError):
            return None


class StatusStore:
    """The model and delegation state as last read, kept for the next start
    (OMN-26620 AC7): the status bar shows it at once, never a made-up name,
    and says it is reading when nothing was saved yet."""

    _path = Path.home() / ".cache" / "onex-tui-status.json"

    @classmethod
    def save(cls, status: ModelTuiStatus) -> None:
        document = status.model_dump(
            include={
                "model",
                "first_url",
                "models",
                "ready_models",
                "runnable_models",
                "delegation",
                "hooks",
            }
        )
        try:
            cls._path.parent.mkdir(parents=True, exist_ok=True)
            cls._path.write_text(json.dumps(document))
        except OSError:
            _LOG.warning("could not remember the status", exc_info=True)

    @classmethod
    def load(cls) -> ModelTuiStatus:
        """The saved state, or an empty one (the bar then says it is reading)."""
        try:
            document = json.loads(cls._path.read_text(encoding="utf-8"))
            return ModelTuiStatus(
                model=document.get("model"),
                delegation=document.get("delegation"),
                models=document.get("models"),
                first_url=document.get("first_url"),
                ready_models=document.get("ready_models"),
                runnable_models=document.get("runnable_models"),
                hooks=document.get("hooks", {}),
            )
        except (OSError, ValueError, AttributeError):
            return ModelTuiStatus()


class AgentStore:
    """The agents whose integration is in progress that the user switched on
    or off on the Delegation tab (OMN-26688), kept for the next start."""

    _path = Path.home() / ".config" / PROGRAM / "tui-agents.json"

    @classmethod
    def load(cls) -> dict[str, bool]:
        try:
            document = json.loads(cls._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(document, dict):
            return {}
        return {
            str(key): value
            for key, value in document.items()
            if isinstance(value, bool)
        }

    @classmethod
    def save(cls, agents: dict[str, bool]) -> None:
        try:
            cls._path.parent.mkdir(parents=True, exist_ok=True)
            cls._path.write_text(json.dumps(agents, sort_keys=True))
        except OSError:
            _LOG.warning("could not remember the agent switches", exc_info=True)


class LaunchStore:
    """How many times the TUI has started on this machine (OMN-26620 AC2)."""

    _path = Path.home() / ".cache" / "onex-tui-launches"

    @classmethod
    def bump(cls) -> int:
        """Count this launch; return how many came before it."""
        try:
            before = int(cls._path.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            before = 0
        try:
            cls._path.parent.mkdir(parents=True, exist_ok=True)
            cls._path.write_text(str(before + 1))
        except OSError:
            _LOG.warning("could not record the TUI launch count", exc_info=True)
        return before


async def apply_theme(app: App[int], name: str) -> bool:
    """Apply a registered theme and keep it for the next start (OMN-26620 AC5);
    False when it is on for this run only (the choice could not be written)."""
    app.theme = name
    return ThemeStore.save(name)


def _braille_supported() -> bool:
    import locale
    import sys

    frames = "".join(tui_design().spinner.frames)

    for stream in (sys.stdout, sys.stderr):
        encoding = getattr(stream, "encoding", None)
        if not encoding:
            continue
        try:
            frames.encode(encoding)
            return True
        except (UnicodeEncodeError, LookupError):
            return False
    try:
        frames.encode(locale.getpreferredencoding(False))
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def _spinner_frames() -> tuple[str, ...]:
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    design = tui_design()
    spinner = getattr(design, "spinner", None)
    if spinner is None:
        spinner = design.activity
    if _braille_supported():
        frames = getattr(spinner, "frames", None)
        if frames:
            return tuple(frames)
    for attr in ("fallback_frames", "ascii_frames", "fallback", "ascii"):
        frames = getattr(spinner, attr, None)
        if frames:
            return tuple(frames)
    activity = design.activity
    if _braille_supported():
        return tuple(activity.frames)
    return ("|", "/", DASH, "\\")


class TaskCard:
    """A delegated task as a card (OMN-26620 AC3, AC9, AC10)."""

    _STATES = (STATE_RUNNING, STATE_DONE, "fallback", "failed")

    def __init__(self, recorded: Mapping[str, object]) -> None:
        self._recorded = dict(recorded)

    @classmethod
    def from_recorded(cls, recorded: Mapping[str, object]) -> TaskCard:
        return cls(recorded)

    @property
    def state(self) -> str:
        raw = str(self._recorded.get("state", STATE_DONE)).strip().lower()
        aliases = {
            "run": STATE_RUNNING,
            STATE_RUNNING: STATE_RUNNING,
            "ok": STATE_DONE,
            STATE_DONE: STATE_DONE,
            "success": STATE_DONE,
            "fallback": "fallback",
            "claude": "fallback",
            "failed": "failed",
            "error": "failed",
            "fail": "failed",
        }
        return aliases.get(raw, STATE_DONE)

    @property
    def model(self) -> str:
        return str(self._recorded.get("model", ""))

    _TASK_FIELDS = ("task", "task_text", "title", "prompt", "summary", "description")

    @property
    def task(self) -> str:
        for field in self._TASK_FIELDS:
            value = self._recorded.get(field)
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""

    @property
    def route(self) -> str:
        raw = str(self._recorded.get("route", "")).strip().lower()
        if raw in ("cheap", "route_cheap"):
            return "cheap"
        if raw in ("fallback", "route_fallback", "claude"):
            return "fallback"
        state = self.state
        if state == "fallback":
            return "fallback"
        if state == "failed":
            return "failed"
        return "cheap"

    def mark(self) -> str:
        glyphs = tui_design().task_card.glyphs
        # The design file names a glyph for every state; an unknown state shows
        # the done one rather than a glyph written here (AC8).
        return glyphs.get(self.state, glyphs.get(STATE_DONE, ""))

    def bar_colour_token(self) -> str:
        card = tui_design().task_card
        return card.bar_colours.get(self.state, card.state_bar_colour)

    def bar_colour(self) -> str:
        """The bar's colour in the theme on screen (AC3, AC5)."""
        token = self.bar_colour_token()
        return str(getattr(active_colours(), token, token))

    @staticmethod
    def _format_tokens(value: object) -> str:
        try:
            number = int(float(str(value)))
        except (OverflowError, TypeError, ValueError):
            return str(value)[:40]
        if abs(number) >= 1000:
            scaled = number / 1000
            if scaled == int(scaled):
                return f"{int(scaled)}k"
            return f"{scaled:.1f}k"
        return str(number)

    def _tokens(self) -> object:
        record = self._recorded
        if record.get("tokens") is not None:
            return record.get("tokens")
        if record.get("total_tokens") is not None:
            return record.get("total_tokens")
        if record.get("tokens_total") is not None:
            return record.get("tokens_total")
        in_tokens = record.get("tokens_in")
        out_tokens = record.get("tokens_out")
        if in_tokens is not None or out_tokens is not None:
            try:
                return int(str(in_tokens or 0)) + int(str(out_tokens or 0))
            except (TypeError, ValueError):
                pass
        return record.get("tokens")

    def _cost(self) -> object:
        return self._recorded.get("cost")

    @staticmethod
    def _decimals(value: object, digits: int) -> str:
        try:
            return f"{float(str(value)):.{digits}f}"
        except ValueError:
            return str(value)

    def facts_line(self) -> str:
        """The card's second line, from the design's templates (AC8). A figure
        the record does not carry reads "not recorded", never "None"."""
        card = tui_design().task_card
        if self.state == "failed":
            return card.failure_template.format(model=self.model)
        tokens, seconds, cost = (
            self._tokens(),
            self._recorded.get("seconds"),
            self._cost(),
        )
        template = (
            card.fallback_facts_template
            if self.state == "fallback"
            else card.facts_template
        )
        return template.format(
            model=self.model,
            tokens=card.not_recorded
            if tokens is None
            else card.tokens_template.format(tokens=self._format_tokens(tokens)),
            seconds=card.not_recorded
            if seconds is None
            else card.seconds_template.format(seconds=self._decimals(seconds, 1)),
            cost=card.not_recorded
            if cost is None
            else card.cost_template.format(cost=self._decimals(cost, 4)),
        )

    def render(self) -> object:
        return Group(*self.lines())

    def lines(self) -> list[Text]:
        """The card's two lines: the state bar, then the facts."""
        card = tui_design().task_card
        bar = tui_design().drawing.card_bar
        head = f"{bar} {self.mark()} {card.labels.get(self.state, self.state)}"
        where = self._recorded.get("where")
        if isinstance(where, str) and where:  # OMN-27629: Local or Cloud
            head += _say("card_where", where=where)
        return [
            Text(
                f"{head}   {self.task}",
                style=self.bar_colour(),
                no_wrap=True,
                overflow="ellipsis",
            ),
            Text(f"{bar}   {self.facts_line()}", no_wrap=True, overflow="ellipsis"),
        ]


class KeyFooter:
    """One-line key footer that drops keys when narrow (OMN-26620 AC4)."""

    def render(self, screen: str, width: float = math.inf) -> Text:
        """The hint line: bold keys, muted words, the design's separator. Keys
        drop in the screen's declared order until it fits ``width``; if even one
        does not fit the line is empty."""
        design = tui_design()
        spec = design.footer.screens.get(screen)
        if spec is None:
            return Text()
        keys = list(spec.keys)
        for label in spec.drop_order:
            if len(self._plain(keys, design.footer.separator)) <= width:
                break
            keys = [key for key in keys if key.label != label]
        if len(self._plain(keys, design.footer.separator)) > width:
            return Text()
        line = Text(no_wrap=True)
        for index, key in enumerate(keys):
            if index:
                line.append(design.footer.separator, style=_style("muted"))
            line.append(key.label, style=_style("foreground", "bold"))
            if key.words:
                line.append(f" {key.words}", style=_style("muted"))
        return line

    @staticmethod
    def _plain(keys: list[ModelTuiFooterKey], separator: str) -> str:
        return separator.join(f"{key.label} {key.words}".rstrip() for key in keys)


class ThemePickScreen(ModalScreen[None]):
    """Themes from ctrl+p: each highlighted theme is shown at once (a live
    preview), Enter keeps it and remembers it, Esc puts the old one back."""

    DEFAULT_CSS = """
    ThemePickScreen { align: center middle; }
    ThemePickScreen > OptionList { width: 40; height: auto; max-height: 20; }
    """
    # ? works in every window (A23 item 1; OMN-26620 amendment 25, AC166).
    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="themes"))

    def __init__(self) -> None:
        super().__init__()
        self._before = ""

    def compose(self) -> ComposeResult:
        yield SelectList(id="themes")

    def on_mount(self) -> None:
        self._before = str(self.app.theme)
        themes = self.query_one("#themes", SelectList)
        names = sorted(self.app.available_themes)
        themes.set_labels({name: name for name in names})
        themes.border_title = tui_design().palette.themes_title
        themes.highlighted = names.index(self._before) if self._before in names else 0
        themes.focus()

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        if event.option.id:
            self.app.theme = event.option.id

    async def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        if event.option.id:
            await apply_theme(self.app, event.option.id)
        self.dismiss()

    def action_cancel(self) -> None:
        self.app.theme = self._before
        self.dismiss()


class PromptInput(Input):
    """The task prompt: ? on an empty prompt is the help key, in a task it is
    text. A digit is always text, so a task may start with a number (amendment 13)."""

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "question_mark" and not self.value:
            event.stop()
            event.prevent_default()
            # One keys window everywhere (Amendment 23, item 35); /help still
            # writes the help into the conversation.
            self.app.push_screen(KeysScreen(page="main"))
            return
        await super()._on_key(event)


class _Line(str):
    """One line of the output, readable as text and as ``.text`` (as a log line was)."""

    @property
    def text(self) -> str:
        return str(self)


def _plain_words(content: object) -> str:
    """The words of something written to the output, without styling or markup."""
    if isinstance(content, Text):
        return content.plain
    markup = getattr(content, "markup", None)  # a rich Markdown keeps its source
    if isinstance(markup, str):
        return markup
    return str(content)


class OutputBlock(Static):
    """One written item of the output; its plain words are kept for copying."""

    def __init__(
        self,
        content: VisualType,
        plain: str,
        classes: str = "",
        colours: ModelTuiTheme | None = None,
    ) -> None:
        super().__init__(content, markup=False, classes=classes)
        self.plain = plain
        #: What was written, and the theme colours it was written in, so a
        #: theme change draws it again (Amendment 23, item 44).
        self.source = content
        self.colours = colours

    def restyle(self, colours: ModelTuiTheme) -> None:
        """Draw the block again in ``colours`` (a written line, not a layout)."""
        if (
            isinstance(self.source, Text)
            and self.colours is not None
            and self.colours != colours
        ):
            self.source = recolour(self.source, self.colours, colours)
            self.update(self.source)
        self.colours = colours

    def redraw(self, content: VisualType, plain: str | None = None) -> None:
        """Draw this block again with new content, e.g. /update's moving bar:
        what it copies and what a theme change redraws follow it."""
        self.source = content
        self.plain = _plain_words(content) if plain is None else plain
        self.colours = colours_for(self.app)
        self.update(content)


class OutputPane(VerticalScroll):
    """The output: a stack of blocks that follows the end, with a block cursor.

    alt+up and alt+down walk the blocks, c copies the selected one, any other
    typing goes back to the prompt. The view follows new output until the reader
    scrolls away, and follows again when they submit or return to the prompt.
    """

    can_focus = True

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.cursor: int | None = None
        self._small = False
        #: The answer of the running task, until it is checked.
        self._unchecked: OutputBlock | None = None

    def on_mount(self) -> None:
        self.anchor()

    @property
    def blocks(self) -> list[OutputBlock]:
        return list(self.query(OutputBlock))

    @property
    def lines(self) -> list[_Line]:
        return [
            _Line(line) for block in self.blocks for line in block.plain.split("\n")
        ]

    def write(
        self, content: VisualType, *, kind: str = "", plain: str | None = None
    ) -> None:
        """Add a block. ``kind`` (user, answer, facts) sets how it is spaced and shaded;
        ``plain`` is what copying gives when the block is drawn with a layout."""
        if isinstance(content, RunCard):
            content.small = self._small
        self.mount(
            OutputBlock(
                content,
                plain if plain is not None else _plain_words(content),
                f"{DASH}{kind}" if kind else "",
                colours=colours_for(self.app),
            )
        )

    def unchecked(self, answer: str) -> None:
        """The answer while it is written and checked, marked so; an empty one takes
        it away (OMN-26620 AC196)."""
        block = self._unchecked
        if not answer:
            self._unchecked = None
            if block is not None:
                block.display = False
                block.remove()
            return
        plain = f"{tui_design().activity.unchecked}\n{answer}"
        if block is None:
            self.write(
                answer_renderable(answer, checked=False), kind="answer", plain=plain
            )
            self._unchecked = self.blocks[-1]
        elif block.plain != plain:
            block.redraw(answer_renderable(answer, checked=False), plain)

    def fit(self, *, small: bool) -> None:
        """A finished task is one line in a small window and a card in a large one
        (OMN-26620 AC199); after a change of size each is drawn again."""
        if small == self._small:
            return
        self._small = small
        for block in self.blocks:
            if isinstance(block.source, RunCard):
                block.source.small = small

    def restyle(self) -> None:
        """The theme changed: every written line in its colours (item 44)."""
        colours = colours_for(self.app)
        for block in self.blocks:
            block.restyle(colours)

    def clear(self) -> None:
        self.cursor = None
        self.remove_children()

    def select(self, index: int | None) -> None:
        blocks = self.blocks
        self.cursor = index
        for position, block in enumerate(blocks):
            block.set_class(position == index, "-cursor")
        if index is not None and 0 <= index < len(blocks):
            self.release_anchor()
            self.scroll_to_widget(blocks[index], animate=False)

    def follow(self) -> None:
        """Clear the cursor and follow the end of the output again."""
        self.select(None)
        self.anchor()
        self.scroll_end(animate=False)

    def step(self, delta: int) -> None:
        """Move the cursor; past the last block returns to the prompt."""
        blocks = self.blocks
        if not blocks:
            return
        if self.cursor is None:
            if delta > 0:
                return
            target = len(blocks) - 1
        else:
            target = self.cursor + delta
        if target >= len(blocks):
            self.leave()
            return
        self.select(max(target, 0))
        self.focus()

    def leave(self) -> None:
        self.follow()
        self.app.query_one("#prompt", Input).focus()

    def on_key(self, event: events.Key) -> None:
        if self.cursor is None:
            return
        blocks = self.blocks
        if event.key == "c" and 0 <= self.cursor < len(blocks):
            self.app.copy_to_clipboard(blocks[self.cursor].plain)
            event.stop()
            event.prevent_default()
        elif event.key == "escape":
            self.leave()
            event.stop()
            event.prevent_default()
        elif event.is_printable and event.character:
            self.leave()
            self.app.query_one("#prompt", Input).insert_text_at_cursor(event.character)
            event.stop()
            event.prevent_default()


def _draw_diagram(design: Any, tick: int = 0) -> Text:
    """Your task, through onex, out to three outcomes (operator design
    2026-12-06; drawn by cli_welcome_cards)."""
    return flow_diagram(design, tick)


def welcome_renderable(tick: int = 0, *, diagram: bool = True) -> Text:
    """The pixel wordmark, the brand line with the version, the headline and the
    subline, then the routing diagram; all centred."""
    design = tui_design()
    welcome = design.welcome
    letter_rows = len(next(iter(welcome.letters.values())))
    text = Text(justify="center", no_wrap=True)
    for row in range(letter_rows):
        for position, char in enumerate(welcome.order):
            style = _style(welcome.letter_styles[position], "bold")
            for cell in welcome.letters[char][row]:
                text.append(
                    welcome.pixel if cell == "#" else " " * len(welcome.pixel), style
                )
            if position < len(welcome.order) - 1:
                text.append(" " * welcome.letter_gap)
        text.append("\n")
    text.append("\n")
    public = _version().split("+")[0]  # the build label is internal
    # With no onex version known, the brand ends at its name (2026-12-06).
    brand = (
        welcome.brand.format(version=design.header.version.format(version=public))
        if public
        else re.sub(r"\W+$", "", welcome.brand.partition("{version}")[0])
    )
    text.append(
        f"{welcome.brand_rule}  {brand}  {welcome.brand_rule}\n", _style("muted")
    )
    text.append("\n")
    text.append(welcome.headline + "\n", _style("foreground", "bold"))
    text.append(welcome.subline, _style("muted"))
    if diagram:
        text.append("\n\n")
        text.append_text(_draw_diagram(design, tick))
    return text


def activity_renderable(frame: str, verb: str, seconds: int, tokens: str = "") -> Text:
    """The live line: the spinner in the brand colour, the verb bold, the rest muted."""
    activity = tui_design().activity
    line = (activity.line_tokens if tokens else activity.line).format(
        frame=frame, verb=verb, seconds=seconds, tokens=tokens
    )
    head = f"{frame} {verb}{tui_design().drawing.ellipsis}"
    text = Text()
    if line.startswith(head):
        text.append(frame, _style("primary", "bold"))
        text.append(line[len(frame) : len(head)], _style("foreground", "bold"))
        text.append(line[len(head) :], _style("muted"))
    else:
        text.append(line, _style("accent", "bold"))
    return text


def flow_renderable(tick: int, stops: Sequence[str]) -> Text:
    """The task's path, ``stop ──●──▶ stop``: the dot moves one step a tick,
    stop to stop, and each stop it has reached shows in the brand colour."""
    gap = tui_design().activity.flow_gap
    legs = max(len(stops) - 1, 1)
    span = (gap - 1) * legs
    at = tick % span
    leg, step = divmod(at, gap - 1)
    text = Text(no_wrap=True)
    for index, stop in enumerate(stops):
        reached = index <= leg
        text.append(
            stop,
            _style("primary", "bold") if reached else _style("foreground", "bold"),
        )
        if index == len(stops) - 1:
            break
        text.append(" ")
        for position in range(gap - 1):
            if index == leg and position == step:
                text.append(tui_design().glyphs.dot_on, _style("accent", "bold"))
            else:
                text.append(tui_design().drawing.line, _style("muted"))
        text.append(tui_design().drawing.arrow + " ", _style("muted"))
    return text


def _code_colours() -> str:
    """Code colours that can be read on this theme: light text means a dark one."""
    colours = active_colours()
    if colours.foreground.startswith("ansi_"):
        # An ANSI theme's text is the terminal's own colour, and style() gives
        # a Style object there, not a colour (A23 f12): its dark flag decides.
        light_text = colours.dark
    else:
        light_text = Color.parse(colours.foreground).brightness > 0.5
    return _say("code_colours_dark" if light_text else "code_colours_light")


class _AnswerCode(CodeBlock):
    """Code on the answer's own background, not on a slab of its own."""

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> ConsoleResult:
        yield Syntax(
            str(self.text).rstrip(),
            self.lexer_name,
            theme=self.theme,
            word_wrap=True,
            background_color="default",
        )


class _AnswerHeading(Heading):
    LEVEL_ALIGN = {}


class AnswerMarkdown(Markdown):
    """An answer's markdown with no filled code (operator, 2026-12-01)."""

    elements: ClassVar[dict[str, type[MarkdownElement]]] = {
        **Markdown.elements,
        "heading_open": _AnswerHeading,
        "fence": _AnswerCode,
        "code_block": _AnswerCode,
    }

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> ConsoleResult:
        inline = RichTheme(
            {
                "markdown.code": _style("info", "bold"),
                "markdown.h1": _style("primary", "bold"),
                "markdown.h2": _style("foreground", "bold"),
                "markdown.h3": _style("foreground", "bold"),
                "markdown.h4": _style("muted", "bold"),
                "markdown.h5": _style("muted", "bold"),
                "markdown.h6": _style("muted"),
            }
        )
        with console.use_theme(inline):
            yield from list(super().__rich_console__(console, options))


def answer_renderable(markdown_text: str, *, checked: bool = True) -> Table:
    """An answer: its own icon in the margin, the text beside it. One that has not
    passed its quality check says so first (OMN-26620 AC196)."""
    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(width=1, no_wrap=True)
    grid.add_column(ratio=1)
    if not checked:
        grid.add_row("", Text(tui_design().activity.unchecked, style=_style("warning")))
    grid.add_row(
        Text(icon("answer"), style=_style("primary" if checked else "muted", "bold")),
        AnswerMarkdown(_printable(markdown_text), code_theme=_code_colours()),
    )
    return grid


class RunCard:
    """A finished task's facts in a box under its answer (operator's design,
    2026-12-01). A number nobody measured is never drawn as zero."""

    #: A narrower card puts its facts under each other.
    _WIDE = 72

    def __init__(
        self, record: Mapping[str, object], saved: float | None, run: str
    ) -> None:
        self._record, self._saved, self._run = record, saved, run
        #: Drawn as one line: the pane it stands in says so.
        self.small = False

    def _tokens(self) -> str:
        """The total, or both sides added; one side alone is not a total."""
        total = _finite(self._record.get("total_tokens"))
        if total and total > 0:
            return str(int(total))
        sides = [_finite(self._record.get(k)) for k in ("tokens_in", "tokens_out")]
        known = [int(n) for n in sides if n is not None and n >= 0]
        both = sum(known)
        return str(both) if both and len(known) == len(sides) else ""

    def _percent(self) -> str:
        cost = _measured_cost({"cost_usd": self._record.get("cost")})
        if cost is None or not self._saved or self._saved < 0:
            return ""
        saved = _finite(self._saved)
        if saved is None:
            return ""
        share = 100 * saved / (saved + cost)
        whole = int(share)  # rounded down: 100% only when nothing was paid
        return f"{whole}%" if whole else "<1%"

    def _facts(self) -> list[tuple[str, str, str, str]]:
        """Each fact's icon, word, value and colour; one with no value is left out."""
        cost = self._record.get("cost")
        none = _say("card_unmeasured")
        model = str(self._record.get("model") or "")
        measured = isinstance(cost, float)
        paid = f"${cost:.4f}" if isinstance(cost, float) else none
        loss = self._saved is not None and self._saved < 0
        sign = DASH if loss else ""
        kept = f"{sign}${abs(self._saved):.4f}" if self._saved else ""
        gain = "warning" if loss else "success"
        plain = "foreground" if measured else "muted"
        facts = [
            (_say("card_model_icon"), _say("card_model"), model, "info"),
            (
                _say("card_tokens_icon"),
                _say("card_tokens"),
                self._tokens(),
                "foreground",
            ),
            (_say("card_cost_icon"), _say("card_cost"), paid, plain),
            (
                _say("card_saved_icon"),
                _say("card_saved"),
                kept if measured else none,
                gain if measured else "muted",
            ),
        ]
        return [fact for fact in facts if fact[2]]

    @staticmethod
    def _pill(words: str, role: str) -> Text:
        """Words on the fill the question has. A tint mixed from the theme's
        background is wrong wherever the terminal's own shows through."""
        return Text(words, style=f"{_style(role, 'bold')} on {_style('chip')}")

    def _head(self) -> Table:
        seconds = self._record.get("seconds")
        head = Table.grid(expand=True)
        head.add_column(ratio=1)
        head.add_column(no_wrap=True)
        title = Text(
            f"{tui_design().glyphs.done} {_say('card_done')}",
            style=_style("success", "bold"),
        )
        where = self._record.get("where")
        if isinstance(where, str) and where:  # OMN-27629: Local or Cloud
            title.append(_say("card_where", where=where), _style("accent", "bold"))
        if self._run:
            branch = tui_design().drawing.branch
            run = _say("card_run", run=self._run.removeprefix("run-"))
            title.append(f"  {branch}  {run}", _style("muted") + " not bold")
        took = (
            _say("card_time", seconds=f"{seconds:.1f}")
            if isinstance(seconds, float)
            else ""
        )
        head.add_row(title, self._pill(took, "foreground") if took else Text(""))
        return head

    def _line(self, width: int) -> Text:
        """The facts in one row, for a small window (OMN-26620 AC199). What has no
        room is left out, the run's name first; then the model's name is cut."""
        facts = {word: (value, role) for _, word, value, role in self._facts()}
        model, _ = facts.get(_say("card_model"), ("", ""))
        tokens, _ = facts.get(_say("card_tokens"), ("", ""))
        cost, paid = facts[_say("card_cost")]
        saved, gain = facts.get(_say("card_saved"), ("", ""))
        if not isinstance(self._record.get("cost"), float):
            cost, saved = _say("run_cost_unmeasured"), ""
        seconds = self._record.get("seconds")
        took = f"{seconds:.1f}" if isinstance(seconds, float) else ""
        run = self._run.removeprefix("run-")
        #: Each part, its colour, and its turn to be left out; 0: never.
        parts = [
            (f"{tui_design().glyphs.done} {_say('card_done')}", "success", 0),
            (model, "info", 0),
            (_say("run_tokens", tokens=tokens) if tokens else "", "foreground", 3),
            (_say("run_seconds", seconds=took) if took else "", "foreground", 0),
            (cost, paid, 0),
            (_say("line_saved", saved=saved) if saved else "", gain, 4),
            (str(self._record.get("where") or ""), "accent", 2),
            (_say("card_run", run=run) if run else "", "muted", 1),
        ]
        between = _say("hint_separator")
        shown = [part for part in parts if part[0]]

        def over() -> int:
            words = sum(cell_len(part[0]) for part in shown)
            return words + cell_len(between) * (len(shown) - 1) - width

        for turn in range(1, 5):
            if over() > 0:
                shown = [part for part in shown if part[2] != turn]
        if model and (cut := over()) > 0:
            name = Text(model)
            name.truncate(max(cell_len(model) - cut, 1), overflow="ellipsis")
            shown[1] = (name.plain, "info", 0)
        line = Text(no_wrap=True, overflow="ellipsis")
        for index, (words, role, _) in enumerate(shown):
            if index:
                line.append(between, _style("muted"))
            line.append(words, _style(role, "bold") if index < 2 else _style(role))
        return line

    @staticmethod
    def _fact(mark: str, word: str, value: str, role: str) -> Table:
        cell = Table.grid(padding=(0, 1))
        cell.add_column(width=1, no_wrap=True)
        cell.add_column(overflow="fold")
        tint = "success" if role == "success" else "info"
        cell.add_row(Text(mark, style=_style(tint)), Text(word, style=_style("muted")))
        cell.add_row("", Text(value, style=_style(role, "bold")))
        return cell

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> ConsoleResult:
        if self.small:
            yield self._line(options.max_width)
            return
        facts = self._facts()
        percent = self._percent()
        mark = (
            self._pill(_say("card_percent", percent=percent), "success")
            if percent
            else Text("")
        )
        grid = Table.grid(expand=True, padding=(0, 1))
        if options.max_width >= self._WIDE:
            branch = tui_design().drawing.branch
            cells: list[RenderableType] = []
            for index, fact in enumerate(facts):
                if index:
                    grid.add_column(width=1, no_wrap=True)
                    cells.append(Text(f"{branch}\n{branch}", style=_style("muted")))
                grid.add_column(ratio=1)
                cells.append(self._fact(*fact))
            if percent:
                grid.add_column(no_wrap=True, vertical="bottom")
                cells.append(mark)
            grid.add_row(*cells)
        else:
            grid.add_column(no_wrap=True)
            grid.add_column(ratio=1, overflow="fold")
            for _, word, value, role in facts:
                words = Text(value, style=_style(role, "bold"))
                if percent and role == "success":
                    words.append("  ").append_text(mark)
                grid.add_row(Text(word, style=_style("muted")), words)
        yield self._head()
        yield Rule(style=_style("muted"))
        yield grid


def task_echo_renderable(task: str) -> Text:
    """The task you typed: the prompt mark in the brand colour, the task in white."""
    text = Text()
    text.append(f"{icon('ask')} ", _style("primary", "bold"))
    text.append(task, _style("foreground", "bold"))
    return text


_FACT_ROLES: dict[str, tuple[str, ...]] = {
    "model": ("accent", "bold"),
    "detail": ("muted",),
    "cost": ("foreground",),
    "saved": ("success",),
}


def facts_renderable(parts: list[tuple[str, str]], run_label: str = "") -> Text:
    """The line under an answer: the model, tokens and time, the cost, and what was saved,
    each in its own colour."""
    text = Text()
    separator = tui_design().drawing.wide_separator
    for index, (value, kind) in enumerate(parts):
        if index:
            text.append(separator, _style("muted"))
        text.append(value, _style(*_FACT_ROLES.get(kind, ("muted",))))
    if run_label:
        text.append(separator + run_label, _style("muted"))
    return text


def guide_text(status: ModelTuiStatus, width: int) -> Text:
    """The Setup guide (A23 item 21, AC133): four numbered cards with each
    step's command and state, in the widest form that fits (operator design
    2026-12-06)."""
    return setup_cards(status, width)


def _bar(fraction: float, width: int) -> str:
    """A horizontal bar with eighth-cell steps."""
    draw = tui_design().drawing
    cells = max(0.0, min(1.0, fraction)) * width
    whole = int(cells)
    part = draw.bar_eighths[int((cells - whole) * 8)] if whole < width else ""
    return (draw.bar_full * whole + part).ljust(width)


class CloudSetupScreen(ModalScreen[bool]):
    """Set up cloud work with one API key (OMN-27629, operator 2026-12-15: the onex
    TUI never sends anyone to a terminal command). The key goes to
    ``onex cloud login --api-key-stdin`` on stdin, never on a command line; the
    gateway says whose key it is. Esc or Cancel saves nothing."""

    CSS = """
    CloudSetupScreen { align: center middle; background: $background 60%; }
    #cs-box { width: 72; max-width: 90%; height: auto; border: round $primary; border-title-color: $primary; border-title-style: bold; padding: 1 2; background: $background; }
    #cs-about { height: auto; color: $text-muted; }
    #cs-field { margin-top: 1; border: round $border; background: transparent; }
    #cs-field:focus { border: round $primary; }
    #cs-said { height: auto; margin-top: 1; }
    #cs-buttons { height: 1; margin-top: 1; align-horizontal: right; }
    #cs-buttons Button { height: 1; min-width: 10; border: none; margin: 0 0 0 2; }
    """
    BINDINGS = [
        Binding("escape", "close", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="config"))

    def __init__(self, runner: ProtocolTuiRunner) -> None:
        super().__init__()
        self._runner = runner
        self._busy = False

    def compose(self) -> ComposeResult:
        name = _environment_badge() or "OmniNode"
        with Vertical(id="cs-box") as box:
            box.border_title = _say("cloud_setup_title")
            yield Static(_say("cloud_setup_about", where=name), id="cs-about")
            yield Input(
                placeholder=_say("cloud_setup_placeholder"),
                password=True,
                id="cs-field",
            )
            yield Static("", id="cs-said")
            with Horizontal(id="cs-buttons"):
                yield Button(_say("cloud_setup_cancel"), id="cs-cancel")
                yield Button(_say("cloud_setup_save"), id="cs-save", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#cs-field", Input).focus()

    def _say_here(self, words: str, role: str) -> None:
        self.query_one("#cs-said", Static).update(Text(_say(words), style=_style(role)))

    def action_close(self) -> None:
        if not self._busy:
            self.dismiss(False)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        await self._save()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "cs-cancel":
            self.action_close()
        elif event.button.id == "cs-save":
            await self._save()

    async def _save(self) -> None:
        if self._busy:
            return
        key = self.query_one("#cs-field", Input).value.strip()
        if not key:
            self._say_here("cloud_setup_empty", "warning")
            return
        self._busy = True
        self._say_here("cloud_setup_checking", "muted")
        try:
            code, _out, err = await self._runner.capture(
                ("cloud", "login", "--api-key-stdin"), stdin=key
            )
        except Exception:  # anything uncaught here closes the app with a traceback
            _LOG.debug("cloud setup failed to run", exc_info=True)
            code, err = 1, ""
        self._busy = False
        if code == 0:
            self.dismiss(True)
            return
        _LOG.debug("cloud setup refused (exit %s): %r", code, err.strip())
        self._say_here("cloud_setup_failed", "error")


def _environment_badge() -> str:
    """DEV or STAGING for this run, "" on prod."""
    return badge_for(run_environment()[0])


class SettingsScreen(ModalScreen[None]):
    """/settings: the account, the environment with a switch, the dashboard and the
    theme (OMN-25070 AC12). Every value is read by the sign-in node's own
    ``settings_view``, the function ``onex settings`` prints; a switch signs out of
    the old environment first, as the CLI does."""

    CSS = """
    SettingsScreen { align: center middle; }
    #sboard { width: 80; max-width: 96%; height: auto; border: round $primary; padding: 0 2; background: $panel; }
    /* A long value wraps in its own column; none is cut (f35, item 5). */
    .srow { height: auto; }
    /* Account and Look side by side, to the row above the key line; real
       buttons drawn as the tabs are, a rounded box, blue with the keyboard
       (Amendment 23, item 38). */
    SettingsScreen.-shelled #sboard { padding: 1 0 1 1; }
    /* Fitted to their content, ending on one row (screen review R1-13). */
    #spanels { layout: grid; grid-size: 2; grid-columns: 1fr 1fr; grid-rows: auto; grid-gutter: 0 1; height: auto; }
    #spanels Panel { width: 100%; height: 100%; padding: 1 1; }
    #senvs { height: auto; margin-top: 1; }
    #saccount-buttons { height: auto; }
    #saccount-buttons Button { margin-right: 1; }
    #settings-cloud { width: auto; min-width: 12; height: 3; border: round $border; padding: 0 1; background: transparent; color: $foreground; text-style: none; }
    #settings-cloud:focus { border: round $primary; color: $primary; text-style: bold; background: transparent; }
    #settings-cloud:hover { border: round $accent; background: transparent; }
    #senvs Static { margin: 1 0 0 0; }
    #saccount { text-style: bold; }
    #sdashboard, #senvironment { margin-top: 1; }
    #snotify { margin-top: 1; }
    #settings-theme, #settings-notify, #settings-motion, #settings-signout, #senvs Button { width: auto; min-width: 12; height: 3; border: round $border; padding: 0 1; background: transparent; color: $foreground; text-style: none; }
    #settings-theme:focus, #settings-notify:focus, #settings-motion:focus, #settings-signout:focus, #senvs Button:focus { border: round $primary; color: $primary; text-style: bold; background: transparent; }
    #settings-theme:hover, #settings-notify:hover, #settings-motion:hover, #settings-signout:hover, #senvs Button:hover { border: round $accent; background: transparent; }
    #snote { height: auto; display: none; margin-bottom: 1; }
    """
    BINDINGS = [
        Binding("escape", "cancel", _say("button_cancel")),
        Binding("question_mark", "keys", _say("keys_title"), show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="settings"))

    def compose(self) -> ComposeResult:
        # One title: the page's own, in the shell (Amendment 23, item 38).
        with Vertical(id="sboard"):
            yield Static("", id="snote")
            with Horizontal(id="spanels"):
                with Panel(_say("settings_account_title"), id="saccount-panel"):
                    yield Static(
                        _say("settings_reading"), id="saccount", classes="srow"
                    )
                    environment = SettingRow(id="senvironment", classes="srow")
                    environment.display = False  # only with a choice (item 38)
                    yield environment
                    yield SettingRow(id="sdashboard", classes="srow")
                    # OMN-27629: what needs a sign-in, said plainly.
                    yield SettingRow(id="slocal", classes="srow")
                    yield SettingRow(id="scloud", classes="srow")
                    yield Horizontal(id="senvs")
                    with Horizontal(id="saccount-buttons"):
                        yield Button(_say("settings_sign_out"), id="settings-signout")
                        cloud = Button(
                            _say("settings_cloud_button"), id="settings-cloud"
                        )
                        cloud.display = False  # only while cloud is not ready
                        yield cloud
                with Panel(_say("settings_look_title"), id="slook"):
                    yield SettingRow(id="stheme", classes="srow")
                    yield Button(_say("settings_theme_button"), id="settings-theme")
                    yield SettingRow(id="snotify", classes="srow")
                    yield Button("", id="settings-notify")
                    yield MotionSwitch()

    def on_mount(self) -> None:
        mount_shell(self, "settings")
        self.on_resize()
        self._show_notifications()
        self.run_worker(self._read(None), exclusive=True, group="settings")

    def on_resize(self) -> None:
        """Below 30 rows no blank row around the title (item 40), and the
        Local work line gives way to the Cloud work line (OMN-27629)."""
        short = self.app.size.height < _TabbedScreen.SHORT_HEIGHT
        self.set_class(short, "-short")
        self.query_one("#slocal", SettingRow).display = not short

    def _show_notifications(self) -> None:
        """The desktop notification switch (AC28): this machine's own, so it
        shows whether or not the account can be read."""
        on = cast("OnexTui", self.app).desktop_notifications
        state = _say(f"settings_notifications_{STATE_ON if on else STATE_OFF}")
        self.query_one("#snotify", SettingRow).update(
            _say("settings_notifications", state=state)
        )
        self.query_one("#settings-notify", Button).label = _say(
            f"settings_notifications_turn_{STATE_OFF if on else STATE_ON}"
        )

    def shown_text(self) -> str:
        """What the person can read on this screen, for the tests and the log."""
        parts = [str(w.render()) for w in self.query(Static)]
        parts += [str(b.label) for b in self.query(Button)]
        return "\n".join(parts)

    async def _read(self, environment: str | None) -> None:
        said: list[str] = []
        try:
            view = await asyncio.to_thread(settings_view, environment, said.append)
        except Exception:  # anything uncaught here closes the app with a traceback
            _LOG.debug("settings failed after saying %s", said, exc_info=True)
            words = "settings_switch_failed"
            if environment is None:
                self.query_one("#saccount", Static).update("")
                words = "settings_read_failed"
                if cast("OnexTui", self.app).sign_command_failed("settings"):
                    words += "_again"
            self._settings_note(Text(_say(words), style=_style("warning")))
            return
        cast("OnexTui", self.app).sign_command_worked("settings")
        await self._show(view, said)
        if environment is not None:
            cast("OnexTui", self.app).refresh_status_soon()

    def _settings_note(self, text: Text) -> None:
        """A note above the panels, taking no row when there is none (item 38)."""
        note = self.query_one("#snote", Static)
        note.update(text)
        note.display = bool(text.plain.strip())

    async def _show(self, view: Mapping[str, object], said: list[str]) -> None:
        account = view.get("account") or _say("header_signed_out")
        current = str(view.get("environment") or "")
        label = view.get("environment_label")
        self.query_one("#saccount", Static).update(
            _say("settings_email", account=account)
        )
        self.query_one("#senvironment", SettingRow).update(
            _say(
                "settings_environment",
                environment=f"{current} ({label})" if label else current,
            )
        )
        self.query_one("#sdashboard", SettingRow).update(
            _say("settings_dashboard", dashboard=view.get("dashboard") or "")
        )
        self.query_one("#slocal", SettingRow).update(_say("settings_local"))
        ready = cloud_ready()
        self.query_one("#scloud", SettingRow).update(
            _say("settings_cloud_ready" if ready else "settings_cloud_setup")
        )
        self.query_one("#settings-cloud", Button).display = not ready
        # Signed out, the button signs in; signed in, it signs out.
        self._signed_out = not view.get("account")
        self.query_one("#settings-signout", Button).label = _say(
            "settings_sign_in" if self._signed_out else "settings_sign_out"
        )
        self.query_one("#stheme", SettingRow).update(
            _say("settings_theme", theme=theme_label(self.app.theme))
        )
        notes = []
        for line in said:
            if line.isprintable() and _SIGNED_OUT_LINE.fullmatch(line):
                notes.append(line)
            elif line.startswith(_UNCONFIRMED_LINE):
                _LOG.debug("settings: %s", line)
                notes.append(_say("settings_sign_out_unconfirmed"))
        self._settings_note(Text("\n".join(notes)))
        envs = self.query_one("#senvs", Horizontal)
        await envs.remove_children()
        names = view.get("environments")
        others = [
            str(name)
            for name in (names if isinstance(names, list) else [])
            if name != current
        ]
        # OMN-27629: customers on prod see no switch; the team picks with
        # onex --dev / --staging, which rules the whole run, so no switch then
        # either. Someone left on another environment gets the way back.
        if team_run() or current == "prod":
            others = []
        listed = names if isinstance(names, list) else []
        self.query_one("#senvironment", SettingRow).display = len(listed) > 1
        if others:
            switch = Static(_say("settings_switch"))
            switch.styles.width = setting_column()  # buttons in the values' column
            await envs.mount(switch)
            await envs.mount_all(Button(name, id=f"env-{name}") for name in others)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button.id or ""
        if button == "settings-notify":
            app = cast("OnexTui", self.app)
            wanted = not app.desktop_notifications
            if NotificationStore.save(wanted):
                app.desktop_notifications = wanted
                self._show_notifications()
            else:
                app.toast(_say("settings_notifications_unsaved"), "error")
        elif button == "settings-theme":
            await cast("OnexTui", self.app).open_tab("themes")
        elif button == "settings-cloud":
            self.app.push_screen(
                CloudSetupScreen(cast("OnexTui", self.app).runner_for_screens()),
                self._cloud_set_up,
            )
        elif button == "settings-signout" and getattr(self, "_signed_out", False):
            app = cast("OnexTui", self.app)
            self.dismiss(None)
            app.push_screen(SignInScreen(again=True, replaces=False))
        elif button == "settings-signout":
            app = cast("OnexTui", self.app)
            self.dismiss(None)
            await app.sign_out()
        elif button.startswith("env-"):
            self.run_worker(
                self._read(button.removeprefix("env-")),
                exclusive=True,
                group="settings",
            )

    def _cloud_set_up(self, saved: bool | None) -> None:
        """Back from Set up cloud: read the page again so Cloud says Ready."""
        if saved:
            cast("OnexTui", self.app).toast(_say("cloud_setup_done"), "success")
            self.run_worker(self._read(None), exclusive=True, group="settings")

    def on_screen_resume(self) -> None:
        """Back from /theme: show the theme just chosen."""
        self.query_one("#stheme", SettingRow).update(
            _say("settings_theme", theme=theme_label(self.app.theme))
        )

    def action_cancel(self) -> None:
        self.dismiss(None)


class _ThemeList(RowBar, OptionList):
    """The themes, onex's own first, then the terminal's, then the others A-Z,
    each group under its name (Amendment 23, item 44)."""

    def fill(self, names: list[str]) -> None:
        ours: list[str] = [n for n in ("onex-dark", "onex-light") if n in names]
        ours += sorted(n for n in names if n.startswith("onex-") and n not in ours)
        terminal = sorted(n for n in names if n.startswith("ansi-"))
        others = sorted(n for n in names if n not in ours and n not in terminal)
        self.clear_options()
        for heading, group in (
            ("themes_group_onex", ours),
            ("themes_group_terminal", terminal),
            ("themes_group_others", others),
        ):
            if not group:
                continue
            self.add_option(
                Option(
                    Text(" " + _say(heading), _style("muted", "bold")), disabled=True
                )
            )
            self.add_options(Option(Text(f"{INDENT}{name}"), id=name) for name in group)

    def show(self, name: str) -> None:
        """Highlight ``name``, or the first theme when it is not listed."""
        try:
            self.highlighted = self.get_option_index(name)
        except OptionDoesNotExist:
            self.highlighted = next(
                at
                for at in range(self.option_count)
                if not self.get_option_at_index(at).disabled
            )


class ThemeScreen(_TabbedScreen[None]):
    """/theme as a full screen: every theme, a live preview and its colour swatches."""

    TAB = "themes"
    NOTE = "#tnote"
    NOTE_FOLDS = True

    def action_tab(self, step: int) -> None:
        """Not one of the tabs: Tab and Shift+Tab move between this screen's parts."""
        if step > 0:
            self.focus_next()
        else:
            self.focus_previous()

    PROBLEM = "problem_themes"

    CSS = """
    ThemeScreen { align: center middle; }
    #tboard { width: 92%; max-width: 160; height: 92%; border: round $primary; padding: 0 2; background: $panel; }
    ThemeScreen.-shelled #tboard { padding: 1 0 1 1; }
    #tboard .summary { display: none; }
    #thead { height: 1; }
    ThemeScreen.-shelled #thead { display: none; }
    #ttitle { width: 1fr; text-style: bold; color: $primary; }
    #tbody { height: 1fr; margin-top: 1; }
    ThemeScreen.-shelled #tbody { margin-top: 0; }
    #tlist { width: 34; height: 1fr; border: round $border; }
    #tlist > .option-list--option-disabled { color: $muted; }
    ThemeScreen.-narrow #tlist { width: 28; }
    #tpreview { width: 1fr; height: 1fr; border: round $primary; padding: 1 2; margin-left: 1; overflow-y: auto; }
    #tnote { height: 1; margin-top: 1; }
    """
    BINDINGS = [Binding("escape", "cancel", _say("button_cancel"))]

    _SWATCHES = ("primary", "secondary", "accent", "success", "warning", "error")

    def __init__(self, selection: ModelTuiSelection) -> None:
        super().__init__()
        self._selection = selection
        self._before = ""

    def compose(self) -> ComposeResult:
        with Vertical(id="tboard"):
            yield _summary(self._selection)
            with Horizontal(id="thead"):
                yield Static(Text(_say("themes_title")), id="ttitle")
            with Horizontal(id="tbody"):
                yield _ThemeList(id="tlist", classes=SELECT)
                yield Static("", id="tpreview")
            note = Static("", id="tnote")
            note.display = False
            yield note

    def on_mount(self) -> None:
        self.set_class(self.app.size.width < FULL_WIDTH, "-narrow")
        self._before = str(self.app.theme)
        themes = self.query_one("#tlist", _ThemeList)
        themes.fill(list(self.app.available_themes))
        themes.border_title = _say("themes_list_title")
        self.query_one("#tpreview", Static).border_title = _say("themes_preview_title")
        themes.show(self._before)
        themes.focus()
        self._preview(self._before)

    def on_resize(self) -> None:
        super().on_resize()
        self.set_class(self.app.size.width < FULL_WIDTH, "-narrow")

    def _preview(self, name: str) -> None:
        theme = self.app.available_themes.get(name)
        if theme is None:
            return
        text = Text()
        text.append(f"{name}\n\n", _style("primary", "bold"))
        text.append(_say("themes_sample_heading") + "\n", _style("foreground", "bold"))
        text.append(_say("themes_sample_text") + "\n\n", _style("muted"))
        # Rows as the pages draw them (Amendment 23, item 44): the selected
        # model, Ready; one Not working; and a key line.
        text.append(_say("themes_sample_header") + "\n", _style("muted"))
        text.append_text(self._sample_row(1, True))
        text.append("\n")
        text.append_text(self._sample_row(2, False))
        text.append("\n\n")
        text.append_text(_tab_hint("hint_themes"))
        text.append("\n\n")
        for role in self._SWATCHES:
            colour = getattr(theme, role, None) or theme.primary
            # A theme names colours the Textual way (ansi_blue): Rich takes
            # them converted, or the preview ends onex (T1).
            swatch = Style(color=Color.parse(str(colour)).rich_color)
            text.append(tui_design().drawing.swatch[:3] + " ", swatch)
        self.query_one("#tpreview", Static).update(text)

    def _sample_row(self, place: int, ready: bool) -> Text:
        """One row of the Models table, drawn in the theme on screen."""
        model = _say(
            "themes_sample_model_ready" if ready else "themes_sample_model_failed"
        )
        status = _say("model_row_ready" if ready else "model_row_failed")
        cells = f"{place}  {set_cell_size(model, 22)} "
        mark = f"{_say('strip_dot')} {status}"
        tint = self.app.theme_variables.get(TINT, "")
        bar = tui_design().selection.bar
        if not ready:
            row = Text(f" {cells}")
            row.append(mark, _style("error"))
            return row
        if tint.startswith("ansi"):  # an ANSI theme: reverse video (item 43)
            row = Text(
                bar,
                Style(color=Color.parse(self.app.theme_variables["accent"]).rich_color),
            )
            row.append(f"{cells}{mark}", Style(bold=True, reverse=True))
            return row
        ground = (
            Style(bgcolor=Color.parse(tint).rich_color, bold=True)
            if tint
            else Style(bold=True)
        )
        row = Text(bar, ground + Style.parse(_style("accent")))
        row.append(cells, ground)
        row.append(mark, ground + Style.parse(_style("success")))
        return row

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        if event.option.id:
            self.app.theme = event.option.id
            self._preview(event.option.id)

    async def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        if event.option.id:
            kept = await apply_theme(self.app, event.option.id)
            # Chosen: Esc no longer puts the old one back.
            self._before = event.option.id
            said = "themes_kept" if kept else "themes_not_kept"
            self._note(
                Text(
                    _say(said, theme=event.option.id),
                    style=_style("success" if kept else "warning"),
                )
            )

    def restyle(self) -> None:
        """The theme changed: the key line is drawn again in its colours."""
        self.show_hint()

    def action_cancel(self) -> None:
        self.app.theme = self._before
        self._close()


def _task_row(task: PastTask, width: int) -> Text:
    """One past task in ``width`` cells: when, its first line, and, with room,
    its model and saving. The mark is green when done, red when not."""
    when = (
        task.at.astimezone().strftime(_say("resume_when")) if task.at else ""
    ).ljust(12)
    glyphs = tui_design().glyphs
    mark = glyphs.done if task.ok else glyphs.failed
    wide = width >= 80
    saved = "" if task.saved_usd is None else f"${task.saved_usd:.2f}"
    tail = f"{set_cell_size(task.model, 24)}  {mark}  {saved:>7}" if wide else mark
    room = max(width - cell_len(when) - cell_len(tail) - 4, 8)
    title = task.title
    if cell_len(title) > room:
        title = set_cell_size(title, room - 1).rstrip() + _say("resume_cut")
    colour = _style("success" if task.ok else "error")
    row = Text(f"{when}  {set_cell_size(title, room)}  ")
    if wide:
        row.append(f"{set_cell_size(task.model, 24)}  ")
    row.append(mark, colour)
    if wide:
        row.append(f"  {saved:>7}")
    return row


class _ResumeSearch(Input):
    """? on the empty search is the page's keys key; typed, it is a letter."""

    def check_consume_key(self, key: str, character: str | None) -> bool:
        if key == "question_mark" and not self.value:
            return False
        return super().check_consume_key(key, character)


class ResumeScreen(_TabbedScreen[None]):
    """/resume (OMN-26620 AC32): past tasks, newest first, searched as you type.
    Enter shows a task and its answer; nothing is run again."""

    CSS = """
    ResumeScreen { background: $background; }
    #rpage { height: 1fr; padding: 1 1; }
    #rpanel { height: 1fr; border: round $accent; border-title-color: $accent; border-title-style: bold; padding: 1 2; }
    #resume-search { height: 1; border: none; padding: 0; background: $surface; margin-bottom: 1; }
    #resume-list { height: 1fr; border: none; padding: 0; background: $background; scrollbar-size-vertical: 0; }
    #resume-card { height: 1fr; display: none; }
    #resume-card Static { height: auto; }
    #resume-none { height: auto; color: $muted; }
    #rnote { height: auto; margin-top: 1; }
    """
    TAB = "resume"
    #: The search takes the keyboard only once it shows (Amendment 23, item
    #: 41): a hidden search must not swallow typed letters ("" and not None:
    #: None means the app's own choice).
    AUTO_FOCUS = ""
    #: Past tasks are Delegation's history: its tab shows as open (2026-12-05).
    SHELL_TAB = "delegation"
    NOTE = "#rnote"
    NOTE_FOLDS = True
    PROBLEM = "problem_resume"
    BINDINGS = [
        Binding("escape", "cancel", _say("button_cancel")),
        Binding("question_mark", "keys_or_type", priority=True, show=False),
    ]

    def action_keys_or_type(self) -> None:
        """? opens the keys, as the page's footer says; in typed words it is
        a letter, as at the task prompt (2026-12-05)."""
        search = self.query_one("#resume-search", Input)
        if self.focused is search and search.value:
            search.insert_text_at_cursor("?")
        else:
            self.action_keys()

    def hint_key(self) -> str:
        cards = self.query("#resume-card")
        if cards and cards.first().display:  # a task is open (review R2-7)
            return "hint_resume_open"
        return "hint_resume" if self._shown_tasks else "hint_resume_empty"

    def __init__(self, selection: ModelTuiSelection) -> None:
        super().__init__()
        self._selection = selection
        self._tasks: tuple[PastTask, ...] = ()
        self._shown_tasks: tuple[PastTask, ...] = ()

    def compose(self) -> ComposeResult:
        with Vertical(id="rpage"):
            with Vertical(id="rpanel", classes="dp-panel"):
                # Amendment 23, item 41: no search until there is something
                # to search; an empty history is said inside the panel.
                search = _ResumeSearch(
                    placeholder=_say("resume_search"), id="resume-search"
                )
                search.display = False
                yield search
                none = Static(_say("resume_empty"), id="resume-none")
                none.display = False
                yield none
                yield SelectList(id="resume-list")
                with VerticalScroll(id="resume-card"):
                    yield Static(id="resume-text")
            note = Static("", id="rnote")
            note.display = False
            yield note

    def on_mount(self) -> None:
        self.query_one("#rpanel").border_title = _say("resume_title")
        self.run_worker(self._read(), group="history", exclusive=True)

    async def _read(self) -> None:
        try:
            self._tasks = await asyncio.to_thread(read_history)
        except HistoryUnreadableError as error:
            _LOG.warning("the task history could not be read: %r", error)
            # Said inside the panel, where an empty history is (item 41).
            none = self.query_one("#resume-none", Static)
            none.update(Text(_say(self.PROBLEM), style=_style("warning")))
            none.display = True
            return
        self.query_one("#resume-none").display = not self._tasks
        search = self.query_one("#resume-search", Input)
        search.display = bool(self._tasks)
        if self._tasks:
            search.focus()
        self._fill()
        app = self.app
        if isinstance(app, OnexTui) and app.resume_open is not None:
            wanted, app.resume_open = app.resume_open, None
            self._open(
                next(
                    (
                        i
                        for i, task in enumerate(self._shown_tasks)
                        if (task.at, task.title) == wanted
                    ),
                    None,
                )
            )

    def _fill(self) -> None:
        typed = self.query_one("#resume-search", Input).value
        self._shown_tasks = search(self._tasks, typed)
        rows = self.query_one("#resume-list", SelectList)
        # Inside the list: less the row's indent and the scrollbar.
        width = (rows.size.width or self.app.size.width - 28) - 4
        rows.set_labels(
            {str(i): _task_row(t, width) for i, t in enumerate(self._shown_tasks)}
        )
        if self._shown_tasks:
            rows.highlighted = 0
        self.show_hint()

    def on_resize(self) -> None:
        super().on_resize()
        if self.query("#resume-list"):
            self.call_after_refresh(self._fill)

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        self._fill()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._open(self.query_one("#resume-list", SelectList).highlighted)

    def on_key(self, event: events.Key) -> None:
        """The arrows move the list while the search line keeps the keyboard."""
        if event.key in ("up", "down") and self.focused is not None:
            if self.query_one("#resume-card", VerticalScroll).display:
                return  # an open task: the arrows scroll it
            rows = self.query_one("#resume-list", SelectList)
            event.stop()
            event.prevent_default()
            if event.key == "up":
                rows.action_cursor_up()
            else:
                rows.action_cursor_down()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._open(event.option_index)

    def action_field(self, step: int) -> None:
        self.on_key(events.Key("down" if step > 0 else "up", None))

    def action_tab(self, step: int) -> None:
        """Not one of the pages Tab cycles: Tab moves between this page's parts."""
        if step > 0:
            self.focus_next()
        else:
            self.focus_previous()

    def _open(self, at: int | None) -> None:
        if at is None or at >= len(self._shown_tasks):
            return
        task = self._shown_tasks[at]
        text = Text()
        when = task.at.astimezone().strftime(_say("resume_when")) if task.at else ""
        saved = (
            _say("resume_not_measured")
            if task.saved_usd is None
            else _say("resume_saved", usd=f"{task.saved_usd:.2f}")
        )
        outcome = _say("resume_ok" if task.ok else "resume_failed")
        text.append(
            _say("hint_separator").join(
                p for p in (when, task.model, outcome, saved) if p
            )
            + "\n\n",
            _style("muted"),
        )
        text.append(task.asked + "\n", _style("foreground", "bold"))
        answer = task.answer.strip()
        self.query_one("#resume-text", Static).update(
            Group(
                text,
                AnswerMarkdown(_printable(answer), code_theme=_code_colours())
                if answer
                else Text("\n" + _say("resume_no_answer")),
            )
        )
        self.query_one("#resume-search").display = False
        self.query_one("#resume-list").display = False
        card = self.query_one("#resume-card", VerticalScroll)
        card.display = True
        card.focus()
        self.show_hint()

    def action_cancel(self) -> None:
        card = self.query_one("#resume-card", VerticalScroll)
        if not card.display:
            self._close()
            return
        card.display = False
        self.query_one("#resume-search").display = bool(self._tasks)
        self.query_one("#resume-list").display = True
        self.query_one("#resume-search").focus()
        self.show_hint()

    def _show_selection(self) -> None:
        """The setup does not change the history: the rows are drawn again."""
        if self.query("#resume-list"):
            self._fill()


def _theme_ansi(name: str, theme: Theme | None = None) -> bool:
    """Whether the theme ``name`` keeps the terminal's own colours: an onex
    theme by its ground, any other by its own ansi flag."""
    design = tui_design()
    for tokens in (design.theme, *design.themes.values()):
        if tokens.name == name:
            return tokens.paint().ansi
    return bool(theme.ansi) if theme is not None else False


#: How long onex may take to end by itself once its window has closed (AC186).
_HUNG_UP_SECONDS = 5


class _Conversation(Vertical):
    """The output with the live line under it. The room for both changes with the window,
    with the command menu and when the first task takes the welcome's place."""

    def on_resize(self) -> None:
        cast(OnexTui, self.app).fit_log()


class OnexTui(ToastApp):
    """The onex terminal UI."""

    SCREENS = {"picker_keys": lambda: KeysScreen(picker=True)}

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
    #promptmark { width: 2; color: $primary; text-style: bold; }
    #prompt { border: none; height: 1; padding: 0; background: $background; }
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
        restore_truecolour(os.environ)  # before the console reads it
        # Each theme keeps the terminal's colours or paints its own (operator
        # 2026-12-05: onex-dark paints black; onex-light and the ANSI themes
        # keep the terminal's). The starting theme's choice, then watch_theme.
        super().__init__(
            ansi_color=_theme_ansi(ThemeStore.load() or tui_design().theme.name)
        )
        self._load_usage = load_usage or _load_usage
        #: Whether the start reads the index once a day for a newer onex
        #: (OMN-25070 AC33); only the real onex TUI asks for it.
        self._check_updates = check_updates
        #: Asks failed local models again when Models opens (OMN-26620 AC97).
        self.recheck_local = _recheck_local
        #: The measured numbers the pages show, as last read.
        self.usage = ModelTuiUsage()
        #: Whether ``usage`` was read at least once.
        self.usage_was_read = False
        #: The past task the next /resume opens on: when it ran, and its title.
        self.resume_open: tuple[datetime | None, str] | None = None
        self._stored_key: StoredKey | None = stored_key
        self._load_index: LoadIndex = load_index or _default_index
        self._read_server: ReadServer = read_server or _default_read_server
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
        if root is None:
            from omnibase_core.cli.cli_commands import cli

            root = cli
        # OMN-26688: only what the prompt can run is loaded (the customer
        # commands, less those a tab replaces); loading every onex command
        # held the first frame back by seconds.
        self._commands = command_tree(root, keep=_runnable)
        self._cli_root = root
        self._runner: ProtocolTuiRunner = runner or HandlerOnexCommand()
        #: The app made its own runner, the real CLI, which is slow to start.
        self._own_runner = runner is None
        self._list_models = list_models
        self._load_status = load_status or globals()["load_status"]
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
        self.removal_undo = RemovalUndo() if runner is None else None
        #: The last removal: what was read, until when, what, delegation then.
        self._undo: tuple[ModelRemovalSnapshot, float, str, bool] | None = None
        self._last_run = ""
        #: OMN-27629 C1/C2: whether a typed task goes to the cloud, and its type.
        #: S1: from the saved choice, while it can run here.
        self._cloud = cloud_saved() and cloud_blocker() is None
        self._cloud_types = task_types()
        self._cloud_type = self._cloud_types[0]
        self._cloud_result_type = ""
        #: C6: the environment this onex uses, read once; DEV or STAGING off prod.
        self._environment = run_environment()
        #: The last run without its run id, for a narrow window.
        self._last_run_short = ""
        self._last_run_cost = ""
        #: The narrowest bar's last run: the cost alone, after "last".
        self._last_run_cost_tight = ""
        self._started = False
        #: The welcome's animation and Settings' Motion switch (E5).
        self.welcome_motion = WelcomeMotion(self, redraw=self._render_guide)
        #: Failures in a row of `onex login` and `onex logout`.
        self._sign_failures: Counter[str] = Counter()
        #: What the next sign-in screen says in place of "please sign in".
        self.gate_notice = ""
        self._active_task: Worker[None] | None = None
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
        # Keys typed after Enter at the prompt, held until what it ran is
        # on screen, then replayed one at a time (K1, K2).
        self._held_keys: list[events.Key] | None = None
        self._replays: list[events.Key] = []
        self._hold_timer: Timer | None = None
        #: The tab a replayed Esc was sent to, until it has closed.
        self._closing_screen: Screen[object] | None = None
        self._spinner: Timer | None = None
        self._history: list[str] = []
        self._recall = 0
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

    def get_driver_class(self) -> type[Driver]:
        """Textual's own driver, on a terminal whose window may close (AC186)."""
        chosen = super().get_driver_class()
        if chosen.__name__ != "LinuxDriver":  # Windows, or named by the environment
            return chosen
        from omnimarket.nodes.node_onex_setup_effect.tui_terminal import TerminalDriver

        return TerminalDriver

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
        if self._check_updates:
            self.run_worker(self._daily_update_check(), group="update-check")

    async def on_unmount(self) -> None:
        """A quit, even during start-up, ends the start-up reads and every onex
        run still in flight, and waits (bounded) until each is reaped, so none
        outlives the app (OMN-26620 AC39). The runs are waited for, not the
        tasks: a gather ends at its first cancelled read, before the others."""
        await stop_and_reap_running(
            read for read in (self._warming, self._dashboard_warm) if read is not None
        )

    async def _daily_update_check(self) -> None:
        """At most once a day, in the background: name a newer onex in one line.

        Offline, slow or failing, it says nothing and never holds up the start
        (OMN-25070 AC33, failure mode 7).
        """
        from omnimarket.models.onex_update import (
            EnumOnexUpdateStatus,
            ModelOnexUpdateRequest,
        )

        if _update_checked_today():
            return
        _note_update_check()
        try:
            plan = await asyncio.wait_for(
                asyncio.to_thread(_updater().plan, ModelOnexUpdateRequest()),
                timeout=_UPDATE_CHECK_TIMEOUT,
            )
        except (ModelOnexError, OSError, TimeoutError, ValueError):
            return
        if plan.status is EnumOnexUpdateStatus.UPDATE:
            self._write(
                Text(
                    _say("update_available", version=plan.target), style=_style("info")
                )
            )

    async def _update_flow(self) -> None:
        """/update: onex update's own plan and install, asked first, then the
        choice to restart (OMN-25070 AC33)."""
        from omnimarket.models.onex_update import (
            EnumOnexUpdateStatus,
            ModelOnexUpdateRequest,
        )

        updater = _updater()
        request = ModelOnexUpdateRequest()
        try:
            plan = await asyncio.to_thread(updater.plan, request)
        except ModelOnexError as error:
            self._write(Text(error.message, style=_style("warning")))
            return
        if plan.status is EnumOnexUpdateStatus.CURRENT:
            self._write(_say("update_current", version=plan.installed))
            return
        if plan.status is EnumOnexUpdateStatus.AHEAD:
            self._write(
                _say("update_ahead", installed=plan.installed, target=plan.target)
            )
            return
        self._write(_say("update_installed", version=plan.installed))
        wanted = await self.push_screen_wait(UpdateScreen(plan.target))
        answered = "update_answered_yes" if wanted else "update_answered_no"
        self._write(_say(answered, version=plan.target))
        if not wanted:
            self._write(_say("update_not_now"))
            return
        self._write(_say("update_updating", version=plan.target))
        pane = self._main().query_one("#output", OutputPane)
        self._write(update_bar_renderable(0))
        bar = pane.blocks[-1]
        shown = [0]

        def progress(percent: int) -> None:
            # Called from uv's thread; the bar only ever moves forward.
            if percent > shown[0]:
                shown[0] = percent
                self.call_from_thread(bar.redraw, update_bar_renderable(percent))

        try:
            await asyncio.to_thread(updater.apply, request, plan, progress)
        except ModelOnexError as error:
            self._write(Text(error.message, style=_style("error")))
            return
        bar.redraw(update_bar_renderable(100))
        self._write(
            Text(_say("update_done", version=plan.target), style=_style("success"))
        )
        with contextlib.suppress(OSError):
            await asyncio.to_thread(updater.repair_delegation)
        if await self.push_screen_wait(RestartScreen()):
            self.exit(RESTART)
            return
        self._write(_say("update_restart"))

    def read_usage_again(self) -> None:
        """Read the measured numbers; the pages that show them draw them."""
        _: Worker[None] = self.run_worker(
            self._read_usage, exclusive=True, group="usage"
        )

    async def _read_usage(self) -> None:
        try:
            self.usage = await self._load_usage()
            self.usage_was_read = True
        except Exception as error:  # a page then says "Not measured"
            _LOG.warning("usage could not be read: %r", error)
            self.usage = self.usage.model_copy(
                update={
                    "days": (),
                    "handled_today": None,
                    "kept_today": None,
                    "failed_today": None,
                    "unreadable": True,
                }
            )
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
        providers, the models' state, delegation and tasks today, as last read;
        a part not read yet is left out. The dot is the worst state shown."""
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
        tasks = self.usage.tasks_today
        if self.usage_was_read and tasks is not None:
            failed = self.usage.failed_today or 0
            parts.append((shell_say("strip_tasks_today", count=tasks), "muted"))
            if failed:  # OMN-26620 AC143: the failures are told apart, in amber
                parts.append((shell_say("strip_tasks_failed", count=failed), "warning"))
        roles = {role for _, role in parts}
        tone = next((r for r in ("error", "warning") if r in roles), "success")
        return tone, parts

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
        self._start_task(self._delegate(task))

    def pop_screen(self) -> AwaitComplete:
        """Every page and window closes through here; the kept task may wait for it."""
        closing = super().pop_screen()
        if self.kept_task is not None:
            self.call_after_refresh(self._run_kept_task)
        return closing

    def _show_status(self, status: ModelTuiStatus) -> None:
        """The status bar and any open /delegation tab show ``status``: a tab
        opened before a read landed is redrawn when it lands (review 2026-11-15)."""
        self._status = status
        self._status_read = True
        self._recheck_cloud()
        self._render_status()
        self._render_guide()
        self._render_next_step()
        self.sync_gate()
        for screen in self.screen_stack:
            if isinstance(screen, DelegationScreen):
                screen.show_state(status.delegation, status.hooks)
        self._run_kept_task()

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
            self.run_worker(self.switch_tab(name), exclusive=True, group="tabs")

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

    def person(self) -> str:
        return signed_in_name() or ""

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
        for receipt in (
            self._last_run,
            self._last_run_short,
            self._last_run_cost,
            self._last_run_cost_tight,
        ):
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

    async def on_event(self, event: events.Event) -> None:
        if not isinstance(event, events.Key) or event.is_forwarded:
            await super().on_event(event)
            return
        if event.key == "escape" and self._toasts.dismiss_errors():
            return  # an error stays until Esc, and that Esc only clears it
        replay = event in self._replays
        if replay:
            self._replays.remove(event)
        elif self._held_keys is not None:
            self._held_keys.append(event)
            return
        main = self._main()
        if self.screen is main and main.focused is None:
            # A tab just closed: the main screen gets its focus back a
            # moment later, and a key typed meanwhile would be lost.
            with contextlib.suppress(NoMatches):
                main.set_focus(main.query_one("#prompt", Input))
        if event.key == "enter" and self._at_prompt():
            # Enter still reaches the prompt after the letters before it; the
            # keys after it wait until what it ran is on screen.
            if self._held_keys is None:
                self._held_keys = []
            self._arm_hold()
            await super().on_event(event)
            return
        closing = self.screen
        await super().on_event(event)
        if not replay:
            return
        if event.key == "escape" and closing is not self._main():
            # Esc closes a tab a moment later, under load after the refresh: the
            # next key waits for the tab to be gone, or the tab takes it.
            self._release_when_closed(closing)
        else:  # the next one once this one's effect is drawn
            self.call_after_refresh(self._release_next)

    def _release_when_closed(self, closing: Screen[object]) -> None:
        """The next held key once ``closing`` is off the screen; the hold timer
        lets it through at the latest when Esc closed nothing."""
        self._closing_screen = closing
        self.call_after_refresh(self._release_if_closed)

    def _release_if_closed(self) -> None:
        closing = self._closing_screen
        if closing is None:
            return  # the hold timer released the key meanwhile
        if self.screen is closing and closing.is_attached:
            self.set_timer(0.01, self._release_if_closed)
            return
        self._release_next()

    def _at_prompt(self) -> bool:
        focused = self.focused
        return (
            focused is not None
            and focused.id == "prompt"
            and self.screen is self._main()
        )

    def _arm_hold(self) -> None:
        """Held keys always go through: at the latest after _HOLD_SECONDS."""
        if self._hold_timer is not None:
            self._hold_timer.stop()
        self._hold_timer = self.set_timer(_HOLD_SECONDS, self._release_next)

    def _release_next(self) -> None:
        """Replay the next held key to whatever is on screen now."""
        if self._held_keys is None:
            return
        if not self._held_keys:
            self._held_keys = None
            if self._hold_timer is not None:
                self._hold_timer.stop()
                self._hold_timer = None
            return
        self._closing_screen = None
        held = self._held_keys.pop(0)
        key = events.Key(held.key, held.character)
        self._replays.append(key)
        self._arm_hold()
        self.post_message(key)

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
        until = _now() + tui_design().feedback.undo_seconds
        self._undo = (snapshot, until, what, self.delegation_on)
        return True

    async def undo_removal(self) -> Text | None:
        """Put the last removal back as it was (AC27)."""
        undo = self.removal_undo
        if self._undo is None or undo is None or not self.can_undo():
            self.toast(_say("undo_nothing"), "info")
            return None
        snapshot, _, what, delegated = self._undo
        self._undo = None
        try:
            done = await asyncio.to_thread(undo.put_back, snapshot)
            problem = "undo_changed"
        except Exception:
            _LOG.warning("the removal was not undone", exc_info=True)
            done, problem = False, "undo_failed"
        await self._refresh_status()
        if not done:
            self.toast(_say(problem), "error")
            return Text(_say(problem), style=_style("warning"))
        if delegated and not self.delegation_on:
            await self.apply_delegation(
                ModelTuiDelegationChoice(
                    on=True, commands=tui_design().delegation.enable
                )
            )
        self.toast(_say("undo_done", what=what), "success")
        return Text(_say("undo_done", what=what), style=_style("success"))

    def _emit(self, line: str) -> None:
        """A streamed command's output line, into the main log."""
        self._write(line)

    def _write(self, text: str | Text, kind: str = "") -> Text | str:
        """Write one line to the main log, and return it so a tab can show it too."""
        self._main().query_one("#output", OutputPane).write(text, kind=kind)
        return text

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

    #: A task typed before ctrl+p, given back when esc closes the menu.
    _before_menu: str = ""
    #: The page ctrl+p was pressed on: esc goes back to it (A23 f4, item 6).
    _menu_from: str = ""

    def action_slash_menu(self) -> None:
        """ctrl+p opens the onex / menu: the same rows in the same order as /
        (Amendment 23, item 34). From a page it closes the page first; over a
        dialog or the sign-in it does nothing."""
        screen = self.screen
        if isinstance(screen, _TabbedScreen):
            self._menu_from = screen.TAB
            screen.close_page()
        elif isinstance(screen, SettingsScreen):
            self._menu_from = "settings"
            screen.dismiss(None)
        elif screen is not self._main():
            return
        else:
            self._menu_from = ""
        self.call_after_refresh(self._open_slash_menu)

    def _open_slash_menu(self) -> None:
        if self.screen is not self._main():  # the page is still busy
            return
        prompt = self._main().query_one("#prompt", Input)
        if prompt.disabled or not prompt.display:
            return
        if not prompt.value.startswith("/"):
            self._before_menu = prompt.value
            prompt.value = "/"
        prompt.cursor_position = len(prompt.value)
        prompt.focus()

    async def _palette_run(self, text: str) -> None:
        """A command chosen from ctrl+p runs as if it had been typed."""
        prompt = self._main().query_one("#prompt", Input)
        await self.on_input_submitted(Input.Submitted(prompt, text))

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
        else:
            palette.fill(self._matches(event.value[1:])[:50])
        self._layout()

    def _block_step(self, delta: int) -> None:
        if self.screen is self._main():  # a tab owns the keys while it is open
            self._main().query_one("#output", OutputPane).step(delta)

    def action_block_up(self) -> None:
        self._block_step(-1)

    def action_block_down(self) -> None:
        self._block_step(1)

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
                self.run_worker(self._shortcut(page))
                return
            if prompt.value.strip() == "/":  # only the key that opened it
                # ctrl+p over typed words gives them back (item 34).
                prompt.value, self._before_menu = self._before_menu, ""
                prompt.cursor_position = len(prompt.value)
            self._layout()
        elif self._active_task is not None:
            self._active_task.cancel()

    def action_interrupt(self) -> None:
        """Ctrl+C cancels the running task (AC29). While a page's own job runs (a
        model test, key save, model add, Docker or dashboard job) it asks "Stop it
        and quit?" first (AC39); with nothing running it quits."""
        if self._active_task is not None:
            self._active_task.cancel()
        elif isinstance(self.screen, QuitWhileBusyScreen):
            return
        elif any(getattr(screen, "_busy", False) for screen in self._screen_stack):
            self.push_screen(QuitWhileBusyScreen(), self._quit_if_chosen)
        else:
            self.exit(0)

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

    def _start_task(self, work: Awaitable[object], *, verb: str = "") -> None:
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
        self._active_task = self.run_worker(
            self._guarded(work, slow),
            group="task",
            exclusive=True,
            exit_on_error=False,
        )
        self._render_status()

    async def _guarded(self, work: Awaitable[object], slow: SlowJob) -> None:
        try:
            await work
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
            self._active_task = None
            self._step = ""
            if self._ticker is not None:
                self._ticker.stop()
            if self._spinner is not None:
                self._spinner.stop()
                self._spinner = None
            self._main().query_one("#activity", Static).display = False
            self._main().query_one("#output", OutputPane).unchecked("")
            self.fit_log()
            self._render_status()
            if self.kept_task is not None:
                self.call_after_refresh(self._run_kept_task)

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

    def _home_plan(self) -> HomePlan:
        """Which guide and flow the home has room for (operator design 2026-12-06)."""
        welcome = tui_design().welcome
        roomy = (
            self.size.width >= welcome.min_width
            and self.size.height >= welcome.min_height
        )
        return home_plan(self._status, self.size.width, self.size.height, roomy=roomy)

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
                done = words.note_started if name == "start" else words.note_stopped
                self._toast(done, ok=True)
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
        text = welcome_renderable(diagram=False)
        return text

    def _who(self) -> Text:
        """The signed-in name at the top right, green; muted words when signed out.
        OMN-27629 C6: DEV or STAGING before it off prod, nothing on prod."""
        tone = "success" if self._status.signed_in else "muted"
        shown = _header_account(self._status) or ""
        if self._status.signed_in:
            shown = signed_in_name() or shown
        if len(shown) > _NAME_CELLS:
            shown = _say("name_cut", shown=shown[: _NAME_CELLS - 1])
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

    def run_sign_in(self, screen: SignInScreen, argv: tuple[str, ...]) -> None:
        self._start_task(
            screen.sign_in(self._runner, argv), verb=self._sign_in_verb("login")
        )

    def busy(self) -> bool:
        return self._active_task is not None

    def cancel_task(self) -> None:
        if self._active_task is not None:
            self._active_task.cancel()

    def gated(self) -> bool:
        """Whether the sign-in screen is up (OMN-25070)."""
        return any(isinstance(screen, SignInScreen) for screen in self._screen_stack)

    def _watch_gate(self) -> None:
        """Look again before showing the sign-in: a file being saved reads as none."""
        if signed_in_account() is None and not self.gated():
            self.set_timer(0.5, self.sync_gate)
        else:
            self.sync_gate()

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

    def sync_gate(self) -> None:
        """Show the sign-in screen while nobody is signed in, and close it after.

        The stored sign-in decides, not the status: a kept status may be old.
        """
        if not self.screen_stack:
            return
        account = signed_in_account()
        if not self._status_read:
            self.show_account(account)  # at once: the read takes seconds
        else:
            self._draw_who()
        if account is None:
            if sign_in_required() and not self.gated():
                self.push_screen(SignInScreen())
        elif isinstance(self.screen, SignInScreen) and not self.screen.again:
            self.screen.dismiss()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Behind the sign-in screen no app key works but leaving and cancelling."""
        # The /update question and the restart choice are answered with keys too.
        answering = isinstance(self.screen, (UpdateScreen, RestartScreen))
        if self.gated() and not answering and action not in ("interrupt", "quit"):
            return False
        return super().check_action(action, parameters)

    def _finish_welcome(self) -> None:
        """A task was sent: the diagram gives the room to the conversation."""
        if self._started:
            return
        self._started = True
        self._layout()

    def _layout(self) -> None:
        """A roomy terminal gets the rounded prompt and, until the reader submits
        something, the welcome; a small one keeps the compact header."""
        welcome = tui_design().welcome
        roomy = (
            self.size.width >= welcome.min_width
            and self.size.height >= welcome.min_height
        )
        main = self._main()
        if not main.query("#welcome"):  # a resize while the app closes
            return
        main.set_class(roomy, "-roomy")
        main.query_one("#output", OutputPane).fit(small=not roomy)
        main.query_one("#welcome").display = roomy
        palette_open = main.query_one("#palette", OptionList).display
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
        main.query_one("#header").display = not roomy
        # The strip repeats the status bar once the page has output (R1-07).
        main.query_one("#summary").display = not roomy and not self._started
        self.welcome_motion.sync()

    def on_resize(self, event: events.Resize) -> None:
        # Textual keeps the new size after this handler, so the page is laid out
        # next: here it would be for the size before (OMN-26620 AC199).
        self.call_next(self._layout)
        self._render_status(event.size.width)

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

    async def action_show_help(self) -> None:
        await self._shortcut("help")

    def action_close_palette(self) -> None:
        self.query_one("#palette", _CommandMenu).shown(False)
        self._layout()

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

    def _recall_entry(self, step: int) -> None:
        """Arrow keys walk earlier entries; past the newest is an empty line."""
        if not self._history:
            return
        self._recall = max(0, min(len(self._history), self._recall + step))
        prompt = self.query_one("#prompt", Input)
        prompt.value = (
            self._history[self._recall] if self._recall < len(self._history) else ""
        )
        prompt.cursor_position = len(prompt.value)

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

    def _recheck_cloud(self) -> None:
        """Cloud stays on only while it can run (OMN-27629 E6, E11, E14): after a
        status read, an environment switch or a cloud task, Local comes back with
        one line saying why."""
        self._environment = run_environment()
        if not self._cloud:
            return
        why = cloud_blocker()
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

    def action_complete(self) -> None:
        if self._in_dialog("tab"):
            return
        palette = self.query_one("#palette", OptionList)
        if palette.display and palette.highlighted is not None:
            option = palette.get_option_at_index(palette.highlighted)
            prompt = self.query_one("#prompt", Input)
            prompt.value = f"/{option.id} "
            prompt.cursor_position = len(prompt.value)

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

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "prompt":  # #key and #url bubble up from a tab
            return
        self._menu_from = ""  # a command was chosen: no page to go back to
        try:
            await self._run_prompt(event.value)
        finally:  # what it ran is on screen: the held keys go to it
            self._release_next()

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
                    self._write(Text(blocked, style=_style("warning")))
                    self._cloud = False
                    self._render_status()
                    return
                self._start_task(
                    self._cloud_delegate(text), verb=tui_design().activity.steps.cloud
                )
                return
            if self._status_read and self._status.models == 0:
                # Nothing to delegate to: say so, never the engine's error, and go
                # where a model is added (AC191).
                said = "task_no_model" if self.kept_task is None else "task_kept_new"
                self._write(task_echo_renderable(text), kind="user")
                self._write(Text(_say(said), style=_style("warning")))
                self.kept_task = text
                await self._shortcut("config")
                return
            self._start_task(self._delegate(text))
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
                self._run(entry, tuple(words)),
                verb=_say("step_command", command=" ".join(words)),
            )
            return
        await self._run(entry, tuple(words))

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

    def runner_for_screens(self) -> ProtocolTuiRunner:
        """The command runner a window opened from Settings uses."""
        return self._runner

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
        if isinstance(screen, _TabbedScreen) and screen in self.screen_stack:
            screen.selection_read(selection)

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
                    parent.refresh_selection()
                    if isinstance(parent, ProvidersScreen) and parent.is_mounted
                    else None
                ),
            )
        elif len(self.screen_stack) < 2:
            await self.push_screen(screen)
        else:
            await self.switch_screen(screen)
        self.tab_pending = None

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
            await self.switch_screen(screen)
        if self.tab_pending == name:
            self.tab_pending = None

    def must_sign_in(self) -> bool:
        """Whether this install needs a sign-in before continuing."""
        return sign_in_required() and self.signed_out()

    def signed_out(self) -> bool:
        """Whether nobody is signed in; before a status read, the stored sign-in says."""
        if self._status.signed_in is None:
            return signed_in_account() is None
        return not self._status.signed_in

    def refresh_status_soon(self) -> None:
        """Read the status again, for a screen that changed the sign-in."""
        self.run_worker(self._refresh_status(), exclusive=True, group="status")

    async def _sign_in_command(self, command: str) -> None:
        """/login and /logout run `onex login` and `onex logout` (OMN-25070).

        As a task: a sign-in waits minutes for the browser, and meanwhile the app
        takes keys and Esc or Ctrl+C cancels it.
        """
        if self._active_task is not None:
            self._write(Text(_say("task_running"), style=_style("warning")))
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
        self._start_task(self._run_sign_in(command), verb=self._sign_in_verb(command))

    def _sign_in_verb(self, command: str) -> str:
        return _say("signing_in" if command == "login" else "signing_out")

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
        self.push_screen(StaySignedInScreen(account), self._stay_signed_in)

    def _stay_signed_in(self, yes: bool | None) -> None:
        if yes:
            self.push_screen(SignInScreen(again=True, replaces=False, token=True))

    async def _run_sign_in(self, command: str) -> None:
        argv = _LOGIN_ARGV if command == "login" else (command,)
        said: deque[str] = deque(maxlen=_LOGGED_LINES)
        try:
            code = await self._runner.stream(argv, said.append)
            failed = bool(code)
            if failed:
                _log_failed_command(command, code, said)
        except OSError:
            _LOG.debug("onex %s could not start", command, exc_info=True)
            failed = True
        if failed:
            self._finish_welcome()
            words = "login_failed" if command == "login" else "logout_failed"
            again = self.sign_command_failed(command)
            cause = _sign_in_cause("\n".join(said)) if command == "login" else None
            if cause:  # A23 f8 (AC134): the cause, in the same words as the gate's
                words = cause.replace("gate_failed_", "login_failed_")
            elif again:
                words += "_again"
            self._write(Text(_say(words), style=_style("warning")))
            self.toast(_say(words), "error")
        else:
            self.sign_command_worked(command)
            if not self._say_unconfirmed_logout(said):
                done = "signed_in_toast" if command == "login" else "signed_out_toast"
                self.toast(_say(done), "success")
        self.refresh_status_soon()
        self.sync_gate()

    def _say_unconfirmed_logout(self, said: Iterable[str]) -> bool:
        """Say that the server did not confirm a sign-out, where it will be read:
        the log, and the sign-in screen that covers it (OMN-25070 AC9)."""
        line = next((x for x in said if x.startswith(_UNCONFIRMED_LOGOUT_LINE)), "")
        if not line:
            return False
        _LOG.debug("onex logout: %s", line)
        self._finish_welcome()
        self._write(Text(_say("logout_unconfirmed"), style=_style("warning")))
        gates = [s for s in self._screen_stack if isinstance(s, SignInScreen)]
        if gates:  # the stored sign-in went before the command ended
            gates[-1].say(_say("logout_unconfirmed"))
        else:
            self.gate_notice = "logout_unconfirmed"
        self.toast(_say("logout_unconfirmed"), "warning")
        return True

    async def _shortcut(self, action: str) -> None:
        if action == "update":
            # A running task keeps the screen; /update waits for it (AC33).
            if self._active_task is not None:
                self._write(Text(_say("task_running"), style=_style("warning")))
                return
            self._finish_welcome()
            self._write(task_echo_renderable("/update"), kind="user")
            self.run_worker(self._update_flow(), exclusive=True, group="update")
            return
        # /metering is the Dashboard with its Usage panel focused (AC48).
        usage_wanted = action == "metering"
        if usage_wanted:
            action = "dashboard"
        if action == "dashboard" and self.must_sign_in():
            # AC10: signed out, the dashboard opens nothing and says what to do.
            self._write(Text(_say("dashboard_signed_out"), style=_style("warning")))
            return
        if action in ("login", "logout"):
            await self._sign_in_command(action)
            return
        if action == "settings":
            await self.push_screen(SettingsScreen())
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
        elif action == "clear":
            self.query_one("#output", OutputPane).clear()
        elif action in {spec.id for spec in tui_design().tabs} | {
            "themes",
            "resume",
        }:
            # A tab stays open until Esc; its actions run while it is open.
            screen = await self.tab_screen(action)
            if usage_wanted and isinstance(screen, DashboardScreen):
                screen.focus_usage = True
            if not self.gated():
                await self.push_screen(screen)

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
        glyphs = tui_design().glyphs
        lines: list[Text] = []
        all_ok = True
        refused_any = False
        for choice in choices or ():
            stored = tuple(
                e.model_id
                for e in (self._selection.entries if self._selection else ())
                if e.provider == choice.provider and not e.server_url
            )
            argv = choice.models_argv(stored)
            if argv[:2] == ("models", "add"):
                argv = (*argv, "--json")
            stdin = choice.key.get_secret_value() + "\n" if choice.key else None
            provider = _label(choice.provider)
            heard: list[str] = []
            results: list[dict[str, object]] = []
            total = len(choice.models)

            def hear(
                raw: str,
                results: list[dict[str, object]] = results,
                heard: list[str] = heard,
                total: int = total,
            ) -> None:
                row = _json_rows(raw)
                if row and row[0].get("model") and row[0].get("status"):
                    results.append(row[0])
                    if progress is not None:
                        progress(
                            _say(
                                "model_tested",
                                done=len(results),
                                total=total,
                                model=row[0]["model"],
                            )
                        )
                elif raw.strip():
                    heard.append(raw.strip())

            if progress is not None:
                progress(
                    _say(
                        "adding_models",
                        provider=provider,
                        models=", ".join(choice.models),
                    )
                )
            code = await self._runner.stream(argv, hear, stdin=stdin)
            refused = _not_saved(argv, results)
            if refused:
                all_ok = False
                refused_any = True
                lines.append(Text(f"{glyphs.failed} {refused}", style=_style("error")))
            elif results or not code:
                lines += [_tested_line(provider, row) for row in results]
                if not results:  # add-model: no per-model results to read
                    lines.append(
                        Text(
                            f"{glyphs.done} "
                            + _say(
                                "setup_ready",
                                provider=provider,
                                models=", ".join(choice.models),
                            ),
                            style=_style("success"),
                        )
                    )
                all_ok = all_ok and all(r.get("status") == "passed" for r in results)
            else:
                all_ok = False
                refused_any = True
                lines.append(
                    Text(
                        f"{glyphs.failed} "
                        + _say(
                            "add_failed",
                            provider=provider,
                            models=", ".join(choice.models),
                            reason=plain_reason(
                                heard[-1] if heard else "", tui_design().reason_chars
                            )
                            or _say("no_answer"),
                        ),
                        style=_style("error"),
                    )
                )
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
        return outcome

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
        code, out, err = 0, "", ""
        for command in commands:
            code, out, err = await self._runner.capture(command)
            if code:
                break
            any_removed = True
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
        undoable = code == 0 and await self._keep_for_undo(snapshot, label)
        return await self._finish_removal(
            outcome, removed=any_removed, ok=code == 0, undoable=undoable
        )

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
        undoable = await self._keep_for_undo(snapshot, named)
        return await self._finish_removal(
            outcome, removed=True, ok=True, undoable=undoable
        )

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
        return outcome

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
            handler = _lazy(_MODEL_SETUP).HandlerModelSetup()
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

    async def _cloud_delegate(self, task: str) -> None:
        """OMN-27629 C3/C5: send the task with `onex cloud delegate --json`; show the
        answer, one receipt line and the dashboard link, or one plain line. A task
        already sent finishes; Cloud is checked again when it ends (E14)."""
        try:
            await self._cloud_delegate_once(task)
        finally:
            self._recheck_cloud()

    async def _cloud_delegate_once(self, task: str) -> None:
        self._write(task_echo_renderable(task), kind="user")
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
        code, out, err = await self._runner.capture(argv)
        waited = time.monotonic() - started  # AC181: as a local task's card
        document = _last_json_object(out)
        failed = _style("error")
        if not document:
            _LOG.warning("cloud task failed (exit %s): %r", code, err.strip())
            said = cloud_failure_line(err, self._cloud_where()) or _say(
                "cloud_could_not_start"
            )
            if cloud_failure_turns_off(err):  # E15: a refused key; Local again
                self._cloud = False
                with contextlib.suppress(OSError):
                    save_cloud(False)
                self._render_status()
            self._write(Text(f"{tui_design().glyphs.failed} {said}", style=failed))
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
                "card_where_cloud",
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
        self._last_run = self._last_run_short = _say("last_cloud_run", model=model)
        self._last_run_cost = self._last_run_cost_tight = ""
        self._render_status()

    async def _delegate(self, task: str) -> None:
        self._write(task_echo_renderable(task), kind="user")
        started = time.monotonic()
        title = task.strip().splitlines()[0] if task.strip() else ""
        argv = ("delegate", task, "--json")
        live = getattr(self._runner, "capture_live", None)
        if live is not None:  # the same command; its log lines reach the drawer
            code, out, err = await live(
                argv, self._debug_hear, hear=self._hear_progress
            )
            self._main().query_one("#output", OutputPane).unchecked("")
        else:
            code, out, err = await self._runner.capture(argv)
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
            asked = result.get("model_name") if isinstance(result, dict) else None
            said = task_failure(
                _printable(raw),
                _printable(str(asked or self._status.model or "")),
                _say,
            )
            self._write(
                Text(f"{tui_design().glyphs.failed} {said}", style=_style("error"))
            )
            self.toast(said, "error")
            self._notify_desktop(title, ok=False, started=started)
            await self._mark_not_working(_printable(raw), asked)
            return
        self.toast(_say("task_done"), "success")
        self._notify_desktop(title, ok=True, started=started)
        metrics = result.get("metrics")
        metrics = metrics if isinstance(metrics, dict) else {}
        named = str(result.get("model_name") or "")
        model = "".join(c for c in named if c.isprintable())
        model = model or _say("run_unknown_model")
        cost = _measured_cost(metrics)
        savings = _finite(metrics.get("cost_savings_usd"))
        record: dict[str, object] = {
            "model": model,
            "state": STATE_DONE,
            "task": task.strip().splitlines()[0] if task.strip() else "",
            "tokens_in": _whole(metrics.get("input_tokens")),
            "tokens_out": _whole(metrics.get("output_tokens")),
            "total_tokens": _whole(metrics.get("total_tokens")),
            "seconds": waited,
            "cost": cost,
            "where": _say("card_where_local"),
        }
        saved: list[tuple[str, str]] = []
        if cost is not None and savings:
            saved.append((_say("run_saved", saved=f"{savings:.4f}"), "saved"))
        elif cost is None:
            saved.append((_say("run_saved_unmeasured"), "detail"))
        run_id = _printable(str(document.get("run_id") or "")) if document else ""
        answer = _printable(str(result["response"]).strip())
        self._main().query_one("#output", OutputPane).write(
            answer_renderable(answer), kind="answer", plain=answer
        )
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
        # The model that answered is the last run's, not the one tried first.
        if cost is None:
            self._last_run_short = _say("last_run_unmeasured", model=model)
            self._last_run_cost = self._last_run_cost_tight = ""
        else:
            amount = f"{cost:.4f}"
            self._last_run_short = _say("last_run", model=model, cost=amount)
            self._last_run_cost = _say("last_run_cost", cost=amount)
            self._last_run_cost_tight = _say("last_run_cost_tight", cost=amount)
        self._last_run = self._last_run_short + (
            _say("hint_separator") + _say("run_id", run=run_id[:8]) if run_id else ""
        )
        self._render_status()


@click.command("tui")
def tui_command() -> None:
    """Open the full-screen onex terminal UI."""
    if OnexTui(check_updates=True).run() == RESTART:
        # Restart now after /update: the updated onex takes this terminal and
        # opens its TUI, as typing onex would (OMN-25070 AC33).
        program = sys.argv[0]
        if os.sep not in program:
            program = shutil.which(program) or program
        os.execv(program, [program])
