# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What every part of the onex TUI uses: its words, the setup it reads, and what it keeps
for the next start. Nothing here knows a page.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import importlib.metadata
import json
import logging
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol, TypeVar, cast
from urllib.parse import urlparse

import click
from omnibase_core.cli.cli_user_config import user_config_path
from pydantic import BaseModel, ConfigDict, SecretStr
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text
from textual.app import App
from textual.screen import Screen
from textual.theme import Theme
from textual.widgets import Static

from omnimarket.handlers.adapter_terminal_environment import switched_on
from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.handlers.model_failure_words import plain_failure
from omnimarket.handlers.routing.provider_feature_flags import provider_turned_off
from omnimarket.handlers.task_context import TaskContext
from omnimarket.models.model_catalog_entry import Deployment, ModelCatalogEntry
from omnimarket.models.model_local_server_details import ModelLocalServerDetails
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import run_environment
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import SlowJob
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import entry_key
from omnimarket.nodes.node_onex_setup_effect.cli_selection import prefix
from omnimarket.nodes.node_onex_setup_effect.cli_shell import say as shell_say
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import (
    DASH,
    DOCKER_STARTING,
    PROGRAM,
    STATE_OFF,
    STATE_ON,
    STATE_RUNNING,
    DelegationState,
)
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import (
    INTERNAL_WORDS as _INTERNAL_WORDS,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.handlers.text_place import (
    places_of,
    servers_asked,
)
from omnimarket.nodes.node_onex_setup_effect.model_readiness import models_that_can_run
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    ModelSetupPickerProvider,
    setup_provider_traits,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_status import (
    ModelTuiStatus,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import ModelTuiUsage
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    badge_for,
)

if TYPE_CHECKING:
    from omnimarket.handlers.model_catalog import ModelsDevIndex
    from omnimarket.handlers.routing.byok_model_listing import (
        ModelByokListedModel,
        ModelByokModelListing,
    )
    from omnimarket.handlers.routing.local_byok_route import LocalModelRecheck


_HELP_CHARS = int(
    packaged_contract_value(
        "omnimarket.nodes.node_onex_setup_effect",
        "tui_bounds",
        "command_help_chars",
    )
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
_SETUP_HANDLER = "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup"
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


def _file_row(path: str, *, width: int) -> Text:
    """One row of the files an ``@`` offers: a path too long for it loses its
    beginning, for the file's own name says most (OMN-26620 AC202)."""
    head = prefix(False)
    room = max(width - cell_len(head), 1)
    shown = path
    while cell_len(shown) > room:
        shown = tui_design().drawing.ellipsis + shown[2:]
    return Text(head + shown, no_wrap=True)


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


#: Under the name it had when the TUI was one file: filters and settings know it.
_LOG = logging.getLogger(f"{__package__}.cli_tui")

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


def _provider_at(host: str) -> str:
    """The name of the provider whose keys go to ``host``; "" for any other server."""
    from omnimarket.handlers.routing.byok_provider_backends import (
        load_byok_provider_catalog,
    )

    for provider, row in load_byok_provider_catalog().items():
        if urlparse(row.endpoint_url or "").hostname == host:
            return _label(provider)
    return ""


def _where_it_went(document: Mapping[str, object] | None) -> str:
    """Where the text of a finished task went, in words (OMN-26620 AC218): the farthest
    of the servers that may have got it, not only the one that answered. It is "" for
    a result that names none."""
    hosts = servers_asked(_find_attempts(document))
    known = {host: _provider_at(host) for host in hosts}
    places = places_of(host for host in hosts if not known[host])
    outside = tuple(
        dict.fromkeys(
            known[host] or host
            for host in hosts
            if known[host] or places[host] == "outside"
        )
    )
    match outside:
        case ():
            if "network" in places.values():
                return _say("went_network")
            return _say("went_nowhere") if places else ""
        case (one,):
            return _say("went_to", provider=one)
        case (one, other):
            return _say("went_to_two", provider=one, other=other)
        case (one, *more):
            return _say("went_to_more", provider=one, count=len(more))
    return ""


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
        self, argv: tuple[str, ...], stdin: str | TaskContext | None = None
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
                    help=command.get_short_help_str(limit=_HELP_CHARS),
                    needs_terminal=_needs_terminal(command),
                )
            )

    # The locked core lists and resolves a group it classes INTERNAL (config,
    # delegation, models) only with this switch on, and /config and /delegation
    # are customer commands here. What the TUI lists and runs is the customer
    # list in tui_design.yaml, so it reads the whole tree and filters itself.
    with switched_on(_CORE_SURFACE_SWITCH):
        walk(root, click.Context(root, info_name=PROGRAM), ())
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


def _model_asked(document: dict[str, object] | None) -> str:
    """The model a failed run asked last. One that it passed over, as a follow-up does
    with other providers (AC201), was not asked."""
    attempts = _find_attempts(document)
    result = document.get("result") if document else None
    named = result.get("model_name") if isinstance(result, dict) else None
    return str((attempts[-1].get("model_id") if attempts else None) or named or "")


def _too_long(document: dict[str, object] | None) -> bool:
    """Whether the task was too long for every model: over the limit that the settings
    give it, or that its server has."""
    classes = {one.get("failure_class") for one in _find_attempts(document)}
    return classes == {"context_too_large"}


def _status_timeout() -> float:
    """How long the status read may take before the bar says it could not read."""
    return tui_design().status_read_seconds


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
_HOLD_SECONDS = float(
    packaged_contract_value(
        "omnimarket.nodes.node_onex_setup_effect",
        "tui_bounds",
        "key_hold_seconds",
    )
)

#: Keys that are held down: the next one follows without waiting for the page.
_HELD_DOWN = frozenset(
    ("up", "down", "left", "right", "pageup", "pagedown", "backspace", "delete")
)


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


def _failed_cost(document: dict[str, object] | None) -> float | None:
    """What a run without an answer cost in USD, or None when that was not measured."""
    found: object = document
    for part in ("result", "terminal_payload", "metrics"):
        found = found.get(part) if isinstance(found, dict) else None
    return _measured_cost(found) if isinstance(found, dict) else None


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
_CLAUDE_RECHECK_S = float(
    packaged_contract_value(
        "omnimarket.nodes.node_onex_setup_effect",
        "tui_bounds",
        "claude_recheck_seconds",
    )
)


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
    local = provider == _lazy(_SETUP_HANDLER).LOCAL_URL_PROVIDER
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
_DOCKER_POLL_S = float(
    packaged_contract_value(
        "omnimarket.nodes.node_onex_setup_effect",
        "tui_bounds",
        "docker_poll_seconds",
    )
)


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


_GATE_SECONDS = float(
    packaged_contract_value(
        "omnimarket.nodes.node_onex_setup_effect",
        "tui_bounds",
        "gate_seconds",
    )
)
#: The longest name shown at the top right.
_NAME_CELLS = 32
# The sign-in command's --code output shares a stream with diagnostics.
_SIGN_IN_CODE_LINE = re.compile(
    r"If the link does not open automatically, please visit https?://\S+"
    r" and enter code .+ to complete sign-in\."
)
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


#: Below this width the Providers panels are stacked, the details under the list.
_STACK_WIDTH = 120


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


_DOCKER_ACTIVE = {STATE_RUNNING, DOCKER_STARTING, "paused", "unhealthy"}


def _version() -> str:
    """The installed version of the customer package (names from the design)."""
    for package in tui_design().header.packages:
        try:
            return importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            continue
    return ""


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

    _path = tui_design().kept.theme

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

    _path = tui_design().kept.status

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

    _path = tui_design().kept.agents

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

    _path = tui_design().kept.launches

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


def _environment_badge() -> str:
    """DEV or STAGING for this run, "" on prod."""
    return badge_for(run_environment()[0])


def _theme_ansi(name: str, theme: Theme | None = None) -> bool:
    """Whether the theme ``name`` keeps the terminal's own colours: an onex
    theme by its ground, any other by its own ansi flag."""
    design = tui_design()
    for tokens in (design.theme, *design.themes.values()):
        if tokens.name == name:
            return tokens.paint().ansi
    return bool(theme.ansi) if theme is not None else False
