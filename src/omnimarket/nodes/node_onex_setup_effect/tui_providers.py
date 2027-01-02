# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Providers page of the onex TUI."""

from __future__ import annotations

import asyncio
import contextlib
import textwrap
from functools import partial
from typing import TYPE_CHECKING, ClassVar, cast

from omnibase_core.cli.cli_user_config import user_config_path
from pydantic import SecretStr
from rich.markup import escape
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Input, Static

from omnimarket.handlers.routing.openrouter_routers import is_openrouter_router
from omnimarket.models.cloud_provider_sync.model_cloud_key_offer import (
    ModelCloudProviderPlaces,
)
from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.nodes.node_onex_setup_effect import cli_config_page
from omnimarket.nodes.node_onex_setup_effect.cli_config_page import (
    GivenModel,
    found_details,
    provider_state,
)
from omnimarket.nodes.node_onex_setup_effect.cli_config_page import (
    details as config_details,
)
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import provider_name
from omnimarket.nodes.node_onex_setup_effect.cli_selection import INDENT, SelectTable
from omnimarket.nodes.node_onex_setup_effect.cli_shell import Panel
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_cloud_places import (
    HandlerSetupCloudPlaces,
    cloud_details,
    cloud_only,
    cloud_status,
    read_cloud_places,
    tested_and_offered,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_provider_rows import (
    HEAD_ROW,
    NONE_ROW,
    HandlerSetupProviderRows,
    spaced,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_save_on_its_way import (
    HandlerSetupSaveOnItsWay,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    ModelSetupPickerProvider,
)
from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _CLOUD_SYNC,
    _KEYS,
    _SERVERS,
    _SETUP_HANDLER,
    _STACK_WIDTH,
    ListModels,
    ModelTuiSelection,
    ModelTuiSetupChoice,
    ProtocolTuiRunner,
    ReadServer,
    TestedCatalog,
    _default_read_server,
    _hint,
    _hosted,
    _key_host,
    _label,
    _lazy,
    _list_for_window,
    _offered,
    _picker,
    _removes_last_runnable,
    _say,
    _when_words,
)
from omnimarket.nodes.node_onex_setup_effect.tui_models import RemoveProviderScreen
from omnimarket.nodes.node_onex_setup_effect.tui_tabs import (
    KeyScreen,
    _TabbedScreen,
    _when_built,
)

if TYPE_CHECKING:
    from omnimarket.models.model_local_server import ModelFoundServer


def cloud_places_now(here: tuple[str, ...]) -> ModelCloudProviderPlaces:
    """Where each provider is. The cloud part is loaded here and not at the start of onex."""
    places: ModelCloudProviderPlaces = _lazy(_CLOUD_SYNC).cloud_places_now(here)
    return places


def saved_cloud_key(provider: str) -> tuple[SecretStr, tuple[str, ...]] | None:
    """The tested key of ``provider`` that is saved here, with its models in order."""
    saved: tuple[SecretStr, tuple[str, ...]] | None = _lazy(
        _CLOUD_SYNC
    ).saved_cloud_key(provider)
    return saved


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
_STEPPED_OVER = ("_gap", HEAD_ROW, NONE_ROW)
#: What the row key of a model server found on this computer starts with (AC190).
_HERE = "here:"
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
    #: Built once, for every page.
    _provider_rows = HandlerSetupProviderRows()
    _cloud_places = HandlerSetupCloudPlaces()
    #: Where each provider is (OMN-28737): nowhere in the cloud until its list is read.
    _cloud = ModelCloudProviderPlaces()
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
        Binding("n", "own_computer", show=False),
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
        #: Whether the read of the cloud's list that began last has ended.
        self._cloud_read = asyncio.Event()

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
        self._read_again()
        self._look_here()
        self._onex.own_computer.watch(self, self._show_details, self._fill)
        if self._onex.kept_task is not None:
            self._empty_note()  # what is set up may have been read already

    @property
    def _onex(self) -> OnexApp:
        return cast("OnexApp", self.app)

    def action_own_computer(self) -> None:
        """Connect this computer, so that its own server answers cloud tasks (OMN-28703)."""
        self._onex.own_computer.press(self.current(), self)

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

    def _read_again(self) -> None:
        """Read the keys and the cloud's list, in place of a read that still runs."""
        before, self._cloud_read = self._cloud_read, asyncio.Event()
        before.set()  # who waited for it waits for this one now
        self.run_worker(self._read_keys(self._cloud_read), exclusive=True, group="keys")

    async def _read_keys(self, read: asyncio.Event) -> None:
        """Where the keys are kept, and each one's start and last four (AC62)."""
        try:
            hosted = [p for p in self._set_up() if _hosted(p)]
            self._stored_here, self._shown_keys = await cli_config_page.read_keys(
                hosted, user_config_path().parent
            )
            self._show_details()
            self._cloud = await read_cloud_places(cloud_places_now, hosted)
        finally:
            read.set()
        if self._built and self.query("#providers"):  # the page may have closed
            self._fill()

    async def _cloud_known(self) -> ModelCloudProviderPlaces:
        """The cloud's list once its read has ended. The test of a key can be faster."""
        while not (read := self._cloud_read).is_set():
            await read.wait()
        return self._cloud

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
        beside = self._stand == "beside"
        if beside or damaged:
            panel.styles.height = "100%" if beside else "auto"
        if damaged:
            return
        search = self.query_one("#provider-search", Input)
        tight = self._tight
        search.display = not tight or self.focused is search or bool(search.value)
        self.call_after_refresh(self._say_details_below)
        if beside:
            return
        table = self.query_one("#providers", _ProviderRows)
        note = self.query_one("#note")
        # Asked, not looked up: a busy computer comes here before a new message is laid out.
        width = self.query_one("#details-panel").size.width - 5  # as in _show_details
        said = note.display and note.get_content_height(self.size, self.size, width)
        if self._reading is not None:
            said += self.query_one("#details").outer_size.height
        said = max(said - _DETAILS_LEAST[self._stand], 0) + (tight and search.display)
        lines = sum(row.height for row in table.ordered_rows)
        shown = max(_LIST_LEAST, min(lines, self._room() - said))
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
        return [*yours, *rest, *cloud_only(self._cloud, {*mine, *written})]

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
        if key == NONE_ROW:
            return self._spanning(name)
        if key.startswith("_"):
            # A heading is the primary colour, bold (2026-12-05).
            weight = _style("primary", "bold") if key == HEAD_ROW else muted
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
        said = _say(does) if does else cloud_status(self._cloud, key)
        status = Text(said, style=muted)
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
        servers = [(_HERE + s.base_url, s.name) for s in self._offered_here()]
        return self._provider_rows.handle(
            wanted, self._ordered(), self._set_up(), servers
        )

    def _lines(self, rows: list[tuple[str, str]]) -> int:
        """The lines ``rows`` take on the screen."""
        return sum(self._tall(key, name) for key, name in rows)

    def _tall(self, key: str, name: str) -> int:
        """The lines a row takes: a long name, or a sentence, wraps."""
        if key == NONE_ROW:
            return len(self._span_lines(name))
        if key.startswith("_"):
            return 1
        return len(self._name_lines(name, self._widths()[0]))

    def _show_damaged(self) -> bool:
        """A damaged settings file is said in a red panel in place of the list
        (OMN-26620 AC118); True when it is."""
        sentence = self._onex.settings_damaged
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
            rows = [row for row in rows if row[0] != NONE_ROW]
            self._choose_stand(self._lines(rows))
            if self._lines(rows) > self._room():
                rows = [row for row in rows if row[0] != HEAD_ROW]
        if not wanted:
            rows = spaced(rows, self._room() - self._lines(rows))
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
        usage, mine = self._onex.usage, self._entries_of(provider)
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
        yours = self._is_yours(provider)
        if yours and _hosted(provider):
            return "hint_config"
        return self._onex.own_computer.hint(provider, yours)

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
        text = config_details(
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
        said = self._cloud_places.handle(
            self._cloud, provider, hosted=_hosted(provider)
        )
        text = cloud_details(text, said, **extra)
        shown.update(self._onex.own_computer.with_state(provider, text))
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
        busy = self._busy or self._onex.can_undo()
        if self._said_on not in (None, self._row_key()) and not busy:
            self._note("")

    def action_refresh(self) -> None:
        if self._busy:
            self._note(_say("still_working"), "warning")
            return
        self._note("")
        self.refresh_selection()
        self._read_again()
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
        if char == "n" and self._onex.own_computer.offers(self.current()):
            return
        if char == "u" and self._onex.can_undo():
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
            local = _lazy(_SETUP_HANDLER).LOCAL_URL_PROVIDER
            self._open_models(local, url=server.base_url, tested=server.models)
        elif provider is None:
            self._look_here()
        elif self._is_yours(provider):
            self._open_models(provider, url=self._stored_url(provider))
        else:
            self._ask_key(provider, change=False)

    def _ask_key(self, provider: str, *, change: bool) -> None:
        # The window sends a typed key before Save: refused here (OMN-26688 AC7).
        if words := _lazy(_KEYS).outside_provider_words(provider):
            self._note(words, "warning")
            return
        window = KeyScreen(
            provider, change=change, runner=self._runner, list_models=self._list_models
        )

        def answered(value: str | None) -> None:
            if not value:
                self.query_one("#providers").focus()
            elif change:
                self._store_key(provider, value)
            else:
                # Kept in memory, not stored: onex stores a key with the
                # models it is for, and those are ticked on the Model tab.
                hosted = _hosted(provider)
                self._open_models(
                    provider,
                    url=None if hosted else value,
                    key=SecretStr(value) if hosted else window.entered_key,
                    tested=window.tested_catalog,
                )

        self.app.push_screen(window, answered)

    def show_again(self, ended: Text | None) -> None:
        """The window over this page is closed: read again, and say how it ended."""
        self.refresh_selection()
        if ended is not None:
            self._note(ended)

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
        app = self._onex
        app.change_page(
            partial(app.open_add_models, provider, url=url, key=key, tested=tested)
        )

    def action_change_key(self) -> None:
        provider = self.current()
        if self._busy or not provider:
            return
        yours = self._is_yours(provider)
        if yours and _hosted(provider):
            self._ask_key(provider, change=True)
            return
        self._note(
            _say(
                "key_none_needed" if yours else "key_not_yours",
                provider=_label(provider),
            )
        )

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
            lambda app: tested_and_offered(
                app,
                self._cloud_known,
                provider,
                saved_cloud_key,
                self._note,
                partial(HandlerSetupSaveOnItsWay().handle, self),
            ),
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
        turn_off = last and self._onex.delegation_on

        async def remove_confirmed(app: OnexApp) -> Text | str | None:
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
        if self._onex.last_refused == provider:
            return True
        ready = {e.provider for e in self._selection.entries if e.status == "ready"}
        return ready == {provider}

    def _first_read_shown(self) -> None:
        self._fill_from_first()
        # A page that opened before this read asked for the keys of no provider.
        self._read_again()
        self._empty_note()

    def _empty_note(self) -> None:
        """What to do first, while nothing is set up; a task that waits says so."""
        if self._selection.entries:
            return
        if self._onex.kept_task is not None:
            self._note(_say("providers_task_kept"))
        elif not self._offered_here():
            self._note(_say("providers_empty"))

    def _show_selection(self) -> None:
        # No summary line here: the rows and the Details say it.
        self._fill()
        self._read_again()
        # A test just run moves Last test (AC72): read what was measured again.
        self._onex.read_usage_again()

    def action_cancel(self) -> None:
        self._close()
