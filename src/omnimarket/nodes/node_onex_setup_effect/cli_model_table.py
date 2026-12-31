# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one model table /config, /model and /delegation show (OMN-23413).

Rows are ModelCatalogEntry values from omnimarket.handlers.model_catalog;
columns, words, colours, filters and sorts come from tui_design.yaml. The
screens pass entries and read selections; none of them formats a model row.
"""

from __future__ import annotations

import re
import textwrap
from collections.abc import Collection, Iterable, Mapping, Sequence
from decimal import Decimal
from typing import cast
from urllib.parse import urlparse

from rich.cells import cell_len
from rich.padding import Padding
from rich.segment import Segment
from rich.style import StyleType
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.coordinate import Coordinate
from textual.message import Message
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import DataTable, Input, Label, Select, Static
from textual.widgets.data_table import RowKey

from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.nodes.node_onex_setup_effect.cli_config_page import (
    GivenModel,
    model_state,
)
from omnimarket.nodes.node_onex_setup_effect.cli_model_page import why
from omnimarket.nodes.node_onex_setup_effect.cli_selection import (
    SelectTable,
    prefix,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _colour
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    ModelTuiModelTable,
    tui_design,
)

#: Between two parts of a help line.
_BETWEEN = tui_design().footer.separator.strip()


def _table() -> ModelTuiModelTable:
    return tui_design().model_table


def _money(value: Decimal) -> str:
    """Dollars with two decimals, more only when the price needs them."""
    text = f"{value:.2f}"
    if value != 0 and Decimal(text) != value:
        text = f"{value.normalize():f}"
    return "$" + text


def price_text(entry: ModelCatalogEntry) -> str:
    """'$0.50 / $2.00', the local word, or the unknown word; unknown is never free."""
    words = _table()
    if entry.deployment == "local":
        return words.price_local
    price_in, price_out = entry.input_usd_per_million, entry.output_usd_per_million
    if price_in is None and price_out is None:
        return words.price_variable if entry.tiered_price else words.price_unknown
    left = _money(price_in) if price_in is not None else words.unknown_mark
    right = _money(price_out) if price_out is not None else words.unknown_mark
    mark = words.price_tier_mark if entry.tiered_price else ""
    return f"{left} / {right}{mark}"


def context_text(tokens: int | None) -> str:
    if tokens is None:
        return _table().unknown_mark
    if tokens < 1_000_000 <= round(tokens / 1000) * 1000:
        tokens = 1_000_000  # 999,600 reads 1M, never 1000K (D7)
    if tokens >= 1_000_000:
        whole, rest = divmod(tokens, 1_000_000)
        return f"{whole}M" if rest == 0 else f"{tokens / 1_000_000:.1f}M"
    return f"{round(tokens / 1000)}K"


def _named(entry: ModelCatalogEntry) -> str:
    """The model's name, and the server that runs it when it runs on one, so two
    servers running a model of one name stay two different rows."""
    if not entry.server_url:
        return entry.model_id
    host = urlparse(entry.server_url).netloc or entry.server_url
    return (
        tui_design().words["model_on_server"].format(model=entry.model_id, server=host)
    )


def provider_name(entry: ModelCatalogEntry) -> str | None:
    """The provider's own name for the model, when it gives one (OMN-26620
    AC110); a model listed only by its id has none."""
    name = (entry.display_name or "").strip()
    return name if name and name != entry.model_id else None


def _name_text(
    entry: ModelCatalogEntry,
    style: StyleType,
    *,
    indent: int = 0,
    server: bool = True,
) -> Text:
    """The provider's name, and the full id on a dim line under it (AC110); a
    model with no provider name is its id alone."""
    model_id = _named(entry) if server else entry.model_id
    named = provider_name(entry)
    if named is None:
        return Text(model_id, style=style)
    text = Text(named, style=style)
    text.append("\n" + " " * indent + model_id, style=_colour("muted"))
    return text


def _folded(text: Text) -> Text:
    """``text`` that folds a line too long for its cell onto the next (AC85)."""
    text.overflow = "fold"
    return text


def _widest(cell: object) -> int:
    """The cells the widest line of ``cell`` takes."""
    return max((cell_len(part) for part in str(cell).split("\n")), default=0)


def _fold(line: Text, room: int) -> Text:
    """``line`` on lines of ``room`` cells, broken at spaces where it has them
    and inside an id where it has none, its colours kept (AC79, AC110)."""
    plain = line.plain
    pieces = textwrap.wrap(plain, width=max(room, 1), break_on_hyphens=False)
    if len(pieces) < 2:
        return line
    offsets: list[int] = []
    at = 0
    for piece in pieces:
        start = plain.find(piece, at)
        offsets.append(start)
        at = start + len(piece)
    parts = line.divide(offsets[1:])
    for part in parts:
        part.rstrip()
    return Text("\n").join(parts)


def _say_beside(text: Text, entry: ModelCatalogEntry, gap: str = "  ") -> None:
    """What is said beside a model: that its provider's kept list has expired
    (AC4) and when it was read (OMN-26688 AC20), or that it is written in the
    settings file (OMN-26620 AC189)."""
    # On use: the catalogue loads the inference code, which the start must not wait for.
    from omnimarket.handlers.model_catalog import expired_words

    text.append(
        expired_words(gap, _table().listing_expired, entry), style=_colour("warning")
    )
    if entry.kept_in:
        text.append(gap + _table().kept, style=_colour("muted"))


def context_words(tokens: int | None) -> str:
    """'32k' or '1M' for a tab table; the unknown mark when no source says."""
    words = _table().tab_table
    if tokens is None:
        return _table().unknown_mark
    if tokens < 1_000_000 <= round(tokens / 1000) * 1000:
        tokens = 1_000_000  # 999,600 reads 1M, never 1000K (D7)
    if tokens >= 1_000_000:
        whole, rest = divmod(tokens, 1_000_000)
        number = f"{whole}" if rest == 0 else f"{tokens / 1_000_000:.1f}"
        return number + words.context_million
    return f"{round(tokens / 1000)}{words.context_thousand}"


def picker_context(tokens: int | None) -> str:
    return context_words(tokens).replace(".0M", "M")


def price_in_words(entry: ModelCatalogEntry, *, output: bool = False) -> str:
    """One price as '$0.10'; the local word for a local model; never free when unknown."""
    if entry.deployment == "local":
        return _table().price_local
    value = entry.output_usd_per_million if output else entry.input_usd_per_million
    return _money(value) if value is not None else _table().price_unknown


def capability_words(entry: ModelCatalogEntry) -> Text:
    """'tools, vision': the supported capabilities in plain lower-case words."""
    supported = [label for label, state in entry.capabilities.items() if state == "yes"]
    if not supported:
        return Text(_table().unknown_mark, style=_colour("muted"))
    joined = _table().tab_table.capability_join.join(s.lower() for s in supported)
    return Text(joined, style=_colour("muted"))


def capability_text(entry: ModelCatalogEntry) -> Text:
    """Supported capabilities as coloured badges; the unknown mark when none is."""
    colours = _table().capability_colours
    supported = [label for label, state in entry.capabilities.items() if state == "yes"]
    if not supported:
        return Text(_table().unknown_mark, style=_colour("muted"))
    text = Text()
    for position, label in enumerate(supported):
        if position:
            text.append(" ")
        text.append(
            label,
            style=f"bold {_colour('background')} on {_colour(colours[position % len(colours)])}",
        )
    return text


def status_text(entry: ModelCatalogEntry) -> Text:
    """The status as a pill: its mark and word, in the status's colour."""
    word = _table().status[entry.status]
    return Text(
        f"{_table().status_pill} {word.text}", style=f"bold {_colour(word.colour)}"
    )


def provider_text(entry: ModelCatalogEntry, label: str) -> Text:
    """The row's bar in its deployment's colour, then the provider and server."""
    bar = _table().deployment[entry.deployment].colour
    text = Text(f"{_table().row_bar} ", style=f"bold {_colour(bar)}")
    text.append(label, style=f"bold {_colour('primary')}")
    if entry.server_url:  # two servers can run one model: say which one this is
        host = urlparse(entry.server_url).netloc or entry.server_url
        text.append(f"  {host}", style=_colour("muted"))
    _say_beside(text, entry)
    return text


def keycaps(help_line: str) -> Text:
    """A help line as keycaps: each "Key action" part shows its key highlighted.

    The parts and their words are the screen's help line in tui_design.yaml;
    the first word of each part is its key.
    """
    text = Text()
    for position, part in enumerate(p.strip() for p in help_line.split(_BETWEEN)):
        key, _, action = part.partition(" ")
        if position:
            text.append("   ")
        text.append(
            f" {key} ", style=f"bold {_colour('background')} on {_colour('secondary')}"
        )
        if action:
            text.append(f" {action}", style=_colour("muted"))
    return text


def deployment_text(entry: ModelCatalogEntry) -> Text:
    word = _table().deployment[entry.deployment]
    return Text(word.text, style=_colour(word.colour))


def row_status(entry: ModelCatalogEntry) -> tuple[str, str, str]:
    """The Models page's dot, word and colour role for a model (AC73)."""
    words = tui_design().words
    if entry.status == "ready":
        word, role = "model_row_ready", "success"
    elif entry.status in ("failed", "unavailable"):
        said = model_state(
            GivenModel(entry.model_id, entry.status, entry.status_reason)
        )[1]
        refused = said == "config_key_refused"
        word = "model_row_refused" if refused else "model_row_failed"
        role = "error"
    else:
        word, role = "model_row_untested", "warning"
    return words["model_dot"], words[word], role


def why_word(entry: ModelCatalogEntry) -> str:
    """The word for why a model is not working; never the provider's own text."""
    if entry.status == "unavailable":
        return "model_why_no_key"
    return why(entry.status_reason)


def model_title(entry: ModelCatalogEntry, entries: Sequence[ModelCatalogEntry]) -> str:
    """How a message or a details title names the model: the provider's own
    name, else its full id, never a cut one (OMN-26620 AC110); its server where
    the list holds more than one."""
    name = provider_name(entry) or entry.model_id
    if entry.server_url and len({e.server_url for e in entries if e.server_url}) > 1:
        host = urlparse(entry.server_url).netloc or entry.server_url
        return tui_design().words["model_on_server"].format(model=name, server=host)
    return name


def price_pair(entry: ModelCatalogEntry) -> str:
    """'$0.50/$2.00', or '$0 local'; unknown is never free."""
    words = tui_design().words
    if entry.deployment == "local":
        return words["model_price_local"]
    price_in, price_out = entry.input_usd_per_million, entry.output_usd_per_million
    if price_in is None and price_out is None:
        return _table().price_variable if entry.tiered_price else _table().price_unknown
    unknown = _table().unknown_mark
    return words["model_price_pair"].format(
        input=_money(price_in) if price_in is not None else unknown,
        output=_money(price_out) if price_out is not None else unknown,
    ) + (_table().price_tier_mark if entry.tiered_price else "")


def entry_key(entry: ModelCatalogEntry) -> str:
    """One row per model, and per server for a model two servers run (OMN-23413)."""
    key = f"{entry.provider}\t{entry.model_id}"
    if entry.connection_id:
        return f"{key}\tconnection:{entry.connection_id}"
    return f"{key}\t{entry.server_url}" if entry.server_url else key


def _search_blob(entry: ModelCatalogEntry, provider_label: str) -> str:
    capabilities = " ".join(k for k, v in entry.capabilities.items() if v == "yes")
    return " ".join(
        (
            provider_label,
            entry.provider,
            entry.model_id,
            entry.display_name,
            entry.server_url or "",
            capabilities,
        )
    ).lower()


def _sort_key(entry: ModelCatalogEntry, sort: str) -> tuple[object, ...]:
    if sort == "context":
        return (-(entry.context_tokens or 0), entry.model_id)
    if sort in ("input", "output"):
        price = (
            entry.input_usd_per_million
            if sort == "input"
            else entry.output_usd_per_million
        )
        return (price is None, price or Decimal(0), entry.model_id)
    return (entry.display_name.lower(), entry.model_id)


def bar_line(*, shown: int, total: int, filter: str, sort: str) -> str:
    """The line above the table: how many are shown, the filter and the sort."""
    words = _table()
    line = words.bar_one if total == 1 else words.bar
    return line.format(shown=shown, total=total, filter=filter, sort=sort)


#: Rows of the Models page that are words, not a model: the cursor steps over
#: them. No provider's name starts with the mark.
_WORDS_ROW = "_"


class _Rows(SelectTable):
    """A row is chosen by one click, not by clicking it a second time."""

    #: The words of each such row, one text per line, drawn across the table.
    spans: Mapping[str, Sequence[Text]] = {}

    def _is_words(self, row: int) -> bool:
        key = self.coordinate_to_cell_key(Coordinate(row, 0)).row_key.value
        return str(key).startswith(_WORDS_ROW)

    def model_row(self, start: int, step: int) -> int | None:
        row = start + step
        while 0 <= row < self.row_count:
            if not self._is_words(row):
                return row
            row += step
        return None

    def render_line(self, y: int) -> Strip:
        head = self.header_height if self.show_header else 0
        if self.spans and y >= head:
            try:
                row_key, line = self._get_offsets(y + int(self.scroll_offset.y))
            except LookupError:
                return super().render_line(y)
            said = self.spans.get(str(row_key.value))
            if said is not None:
                words = said[line] if line < len(said) else Text()
                strip = Strip(
                    [
                        Segment(s.text, self.rich_style + (s.style or None))
                        for s in words.render(self.app.console)
                        if s.text != "\n"
                    ]
                )
                return strip.adjust_cell_length(self.size.width, self.rich_style)
        return super().render_line(y)

    def _update_dimensions(self, new_rows: Iterable[RowKey]) -> None:
        """Draw again once the columns are measured. Textual 8 keys its drawn
        cells without the column width, so a paint that landed before this
        step would leave them cut to the old width (OMN-26620)."""
        super()._update_dimensions(new_rows)
        self._clear_caches()
        self.refresh()

    def watch_cursor_coordinate(
        self, old_coordinate: Coordinate, new_coordinate: Coordinate
    ) -> None:
        super().watch_cursor_coordinate(old_coordinate, new_coordinate)
        row = new_coordinate.row
        if row < self.row_count and self._is_words(row):
            step = 1 if row >= old_coordinate.row else -1
            to = self.model_row(row, step)
            if to is None:
                to = self.model_row(row, -step)
            if to is not None:
                self.move_cursor(row=to)

    def action_cursor_down(self) -> None:
        to = self.model_row(self.cursor_row, 1)
        if to is not None:
            self.move_cursor(row=to)
            return
        past = getattr(self.screen, "past_last_row", None)
        if callable(past):
            past()

    def action_cursor_up(self) -> None:
        """Up on the first row moves to the field above, so the keyboard is
        never held in the list (a real terminal on 2026-11-26: with a server's
        models loaded, the providers above could not be reached)."""
        to = self.model_row(self.cursor_row, -1)
        if to is None:
            self.screen.focus_previous()
            return
        self.move_cursor(row=to)

    async def _on_click(self, event: events.Click) -> None:
        # Textual also runs DataTable's own click handler after this one, and it
        # selects only a click on the cell the cursor is already on. Moving the
        # cursor to the clicked cell first makes every click such a click.
        row = event.style.meta.get("row", -1)
        column = event.style.meta.get("column", -1)
        if isinstance(row, int) and isinstance(column, int) and row >= 0 <= column:
            self.cursor_coordinate = Coordinate(row, column)


def cut_middle(name: Text, room: int) -> Text:
    """``name`` in ``room`` cells with "…" in the middle: the start names the
    model and the end its server, so two servers' copies stay apart."""
    plain = name.plain
    keep = room - 1
    head = (keep + 1) // 2
    tail = keep - head
    if keep <= 0 or len(plain) != cell_len(plain):  # wide glyphs: cut the end
        cut = name.copy()
        cut.truncate(room, overflow="ellipsis")
        return cut
    cut = name[:head]
    cut.append(tui_design().words["deleg_cut"], style=_colour("muted"))
    if tail:
        cut.append_text(name[len(plain) - tail :])
    return cut


#: A model name is never cut shorter than this: past it, the table scrolls.
_NAME_FLOOR = 14


class ModelTable(Widget):
    """Search, filter and sort a model list; optionally tick any number of rows."""

    #: A page on a short window keeps no blank rows between its parts
    #: (Amendment 23, item 36).
    compact: bool = False

    DEFAULT_CSS = """
    ModelTable { height: 1fr; }
    /* a row of space between the search box and the column names (M3) */
    ModelTable #mt-search { margin-bottom: 1; }
    /* Column names are quiet: muted bold words, no coloured bar. Textual's
       default is white on $panel, and white on bright blue in ANSI (M1, M2). */
    ModelTable DataTable > .datatable--header {
        background: $background; color: $text-muted; text-style: bold;
    }
    ModelTable DataTable:ansi > .datatable--header {
        background: ansi_default; color: TERMINAL_MUTED; text-style: bold;
    }
    ModelTable DataTable > .datatable--header-hover { background: $background; }
    ModelTable DataTable:ansi > .datatable--header-hover { background: ansi_default; }
    ModelTable #mt-bar { height: 1; color: $text-muted; }
    ModelTable DataTable { height: 1fr; }
    /* A ruled layout's column names: above a line, as /config's (OMN-26688). */
    ModelTable #mt-head { display: none; height: 2; border-bottom: solid $border; }
    ModelTable #mt-head Static { width: auto; height: 1; color: $text-muted; text-style: bold; }
    """.replace("TERMINAL_MUTED", str(tui_design().terminal_tokens["muted"]))
    BINDINGS = [
        Binding("space", "tick", "Tick", show=False),
        Binding("d,i", "details", tui_design().words["config_details"], show=False),
        Binding("f", "filter", "Filter", show=False),
        Binding("s", "sort", tui_design().words["picker_sort"], show=False),
        Binding("slash", "search", "Search", show=False),
    ]

    class Ticked(Message):
        def __init__(self, table: ModelTable) -> None:
            super().__init__()
            self.table = table

    class Chosen(Message):
        def __init__(self, entry: ModelCatalogEntry) -> None:
            super().__init__()
            self.entry = entry

    def __init__(
        self,
        *,
        selectable: bool,
        provider_labels: dict[str, str] | None = None,
        id: str | None = None,
        layout: str | None = None,
    ) -> None:
        super().__init__(id=id)
        #: A tab layout from tui_design.yaml (model_table.tab_table.layouts), or
        #: None for the classic table with its search, filter and sort bar.
        self._layout = layout
        #: How many digits the last position has (the Delegation list).
        self._digits = 1
        #: The row tried first, drawn with the first marker (the Model tab).
        self._first: str | None = None
        #: The Models page (AC73): each row's number in delegation's order, the
        #: rows skipped as not working, and the line under the numbered ones.
        self._ranks: Mapping[str, int] = {}
        #: The groups under the ordered models: heading, then the rows' keys.
        self._below: Sequence[tuple[str, Collection[str]]] = ()
        self._line = ""
        self._selectable = selectable
        self._labels = provider_labels or {}
        self._entries: tuple[ModelCatalogEntry, ...] = ()
        self._ticked: list[str] = []
        self._filter = _table().filters[0]
        self._sort = _table().sorts[0]

    def compose(self) -> ComposeResult:
        yield Input(placeholder=_table().search_placeholder, id="mt-search")
        yield Static("", id="mt-bar")
        yield Horizontal(id="mt-head")
        yield _Rows(id="mt-rows", cursor_type="row", zebra_stripes=True)

    def on_mount(self) -> None:
        rows = self.query_one("#mt-rows", _Rows)
        rows.painter = self._row_cells
        # The rows are not Statics: drawn again in a new theme's colours, or
        # onex-dark's pale words stay on a light terminal (Amendment 23).
        self.app.theme_changed_signal.subscribe(
            self, lambda _theme: self.call_after_refresh(self._redraw)
        )
        if self._layout is not None:
            spec = _table().tab_table.layouts[self._layout]
            rows.show_header = spec.header and not spec.ruled
            rows.zebra_stripes = spec.ruled
            self.query_one("#mt-search").display = spec.search
            self.query_one("#mt-bar").display = False
            head = self.query_one("#mt-head", Horizontal)
            head.display = spec.ruled
            for tab_column in spec.columns:
                if tab_column.key == "pick" and not self._selectable:
                    continue
                rows.add_column(tab_column.title, key=tab_column.key)
                if spec.ruled:
                    head.mount(
                        Static(Text(tab_column.title), id=f"mth-{tab_column.key}")
                    )
        else:
            for column in _table().columns:
                if column.key == "pick" and not self._selectable:
                    continue
                rows.add_column(column.title, key=column.key)
        self._redraw()

    def set_first(self, key: str | None) -> None:
        """Mark one row (by entry_key) as the model tried first."""
        self._first = key
        if self.is_mounted:
            self._redraw()

    def _label(self, entry: ModelCatalogEntry) -> str:
        """The row's own label (a local server's kind) before the provider's."""
        return entry.provider_label or self._labels.get(entry.provider, entry.provider)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Space ticks only where rows can be ticked; elsewhere the screen has it.
        The Models page keeps delegation's order, so nothing filters or sorts it."""
        if self._layout == "page" and action in ("filter", "sort", "search"):
            return False
        return not (action == "tick" and not self._selectable)

    # -- data -------------------------------------------------------------
    def set_entries(self, entries: Sequence[ModelCatalogEntry]) -> None:
        """New rows; ticks survive only for rows still present."""
        self._entries = tuple(entries)
        present = {entry_key(e) for e in self._entries}
        self._ticked = [key for key in self._ticked if key in present]
        if self.is_mounted:
            self._redraw()

    def set_page(
        self,
        entries: Sequence[ModelCatalogEntry],
        *,
        ranks: Mapping[str, int],
        below: Sequence[tuple[str, Collection[str]]],
        line: str,
    ) -> None:
        """The Models page's rows, already in the order to draw them."""
        self._ranks, self._below, self._line = ranks, below, line
        self.set_entries(entries)

    def row_of(self, key: str) -> int | None:
        rows = self.query_one("#mt-rows", DataTable)
        return rows.get_row_index(key) if key in rows.rows else None

    def set_ticked(self, keys: Sequence[str]) -> None:
        self._ticked = list(dict.fromkeys(keys))
        if self.is_mounted:
            self._redraw()

    @property
    def ticked(self) -> tuple[ModelCatalogEntry, ...]:
        """Ticked rows, in the order they were ticked."""
        by_key = {entry_key(e): e for e in self._entries}
        return tuple(by_key[key] for key in self._ticked if key in by_key)

    @property
    def entries(self) -> tuple[ModelCatalogEntry, ...]:
        return self._entries

    def focus_rows(self) -> None:
        """Put the keyboard on the list, so Space ticks straight away."""
        self.query_one("#mt-rows", DataTable).focus()

    def current(self) -> ModelCatalogEntry | None:
        found = list(self.query("#mt-rows").results(DataTable))
        if not found or not found[0].row_count:
            return None
        rows = found[0]
        key = rows.coordinate_to_cell_key(rows.cursor_coordinate).row_key.value
        return next((e for e in self._entries if entry_key(e) == key), None)

    # -- rendering --------------------------------------------------------
    def _visible(self) -> list[ModelCatalogEntry]:
        words = self.query_one("#mt-search", Input).value.lower().split()
        shown = [
            e
            for e in self._entries
            if (self._filter == _table().filters[0] or e.deployment == self._filter)
            and all(w in _search_blob(e, self._label(e)) for w in words)
        ]
        if self._layout is not None:  # a tab keeps the order delegation tries them in
            return shown
        return sorted(shown, key=lambda e: _sort_key(e, self._sort))

    def _tab_cells(
        self, entry: ModelCatalogEntry, position: int, name_style: StyleType
    ) -> list[object]:
        """A row of a tab layout: plain words, no coloured pills."""
        words = _table().tab_table
        cells: list[object] = []
        for column in words.layouts[self._layout or ""].columns:
            key = column.key
            if key == "pick":
                if self._selectable:
                    on = entry_key(entry) in self._ticked
                    cells.append(
                        Text(
                            words.ticked if on else words.unticked,
                            style=_colour("success" if on else "muted"),
                        )
                    )
            elif key == "model":
                named = _name_text(entry, name_style)
                _say_beside(named, entry)
                cells.append(named)
            elif key == "model_numbered":
                # The position in the name cell, right-aligned, as the Model
                # tab leads with its marker: one column fewer, so an
                # 80-column window keeps the status whole.
                # Assembled: a base style would colour the selected name too.
                number = f"{position:>{self._digits}} "
                named = Text(number, style=_colour("muted"))
                named.append_text(_name_text(entry, name_style, indent=len(number)))
                _say_beside(named, entry)
                cells.append(named)
            elif key == "model_marked":
                first = entry_key(entry) == self._first
                mark = (words.marker_first if first else words.marker_other) + " "
                marked = Text(mark, style=_colour("primary" if first else "muted"))
                marked.append_text(_name_text(entry, name_style, indent=len(mark)))
                _say_beside(marked, entry)
                cells.append(marked)
            elif key == "rank":
                rank = self._ranks.get(entry_key(entry))
                cells.append(Text(str(rank or ""), style=_colour("muted")))
            elif key == "model_first":
                # The provider's name, and the full id under it, dim (AC110).
                title = Text(model_title(entry, self._entries), style=name_style)
                if provider_name(entry) is not None:
                    title.append("\n" + entry.model_id, style=_colour("muted"))
                cells.append(title)
            elif key == "provider_name":
                muted = name_style and _colour("muted")
                named = Text(self._label(entry), style=muted)
                # On the page, a line of its own: the columns keep their places.
                _say_beside(named, entry, "\n" if self._layout == "page" else "  ")
                cells.append(named)
            elif key == "state":
                glyph, said, role = row_status(entry)
                cells.append(Text(f"{glyph} {said}", style=_colour(role)))
            elif key == "price_pair":
                cells.append(Text(price_pair(entry), style=_colour("muted")))
            elif key == "context":
                cells.append(Text(context_words(entry.context_tokens)))
            elif key == "price_in":
                cells.append(Text(price_in_words(entry)))
            elif key == "price_out":
                cells.append(Text(price_in_words(entry, output=True)))
            elif key == "capabilities":
                cells.append(capability_words(entry))
            elif key == "status":
                word = words.status[entry.status]
                cells.append(Text(word.text, style=_colour(word.colour)))
        return cells

    def _cells(
        self, entry: ModelCatalogEntry, position: int = 0, *, selected: bool = False
    ) -> list[object]:
        """A row's cells. The marker leads the first one; the selected row's
        name has no colour of its own, so the selection's is drawn."""
        name_style = "" if selected else _colour("foreground")
        cells = (
            self._tab_cells(entry, position, name_style)
            if self._layout is not None
            else self._classic_cells(entry, name_style)
        )
        # The Model page's rows are set in by the cell's own padding.
        if cells and self._layout != "page":
            cells[0] = Text.assemble(prefix(selected), cast(Text, cells[0]))
        return cells

    def _row_cells(self, key: str, selected: bool) -> list[object] | None:
        """One row drawn again, as the selection moves to it or off it."""
        for position, entry in enumerate(self._visible(), start=1):
            if entry_key(entry) == key:
                cells = self._cells(entry, position, selected=selected)
                self._cut_names([cells])
                return cells
        return None

    def _classic_cells(
        self, entry: ModelCatalogEntry, name_style: StyleType
    ) -> list[object]:
        words = _table()
        cells: list[object] = []
        for column in words.columns:
            if column.key == "pick":
                if self._selectable:
                    on = entry_key(entry) in self._ticked
                    mark = words.ticked if on else words.unticked
                    cells.append(
                        Text(mark, style=_colour("success" if on else "muted"))
                    )
            elif column.key == "provider":
                cells.append(provider_text(entry, self._label(entry)))
            elif column.key == "model":
                cells.append(Text(entry.model_id, style=name_style))
            elif column.key == "context":
                cells.append(Text(context_text(entry.context_tokens), justify="right"))
            elif column.key == "price":
                price = price_text(entry)
                known = (
                    entry.input_usd_per_million is not None
                    or entry.deployment == "local"
                )
                cells.append(Text(price, style=_colour("accent" if known else "muted")))
            elif column.key == "capabilities":
                cells.append(capability_text(entry))
            elif column.key == "status":
                cells.append(status_text(entry))
        return cells

    def on_resize(self) -> None:
        if self._layout is not None:  # names are fitted to the width
            self.call_after_refresh(self._redraw)

    def _fit_names(self, rows: DataTable[object], built: list[list[object]]) -> None:
        """Shorten long model names with "…" so every other column, the
        status last of all, keeps its full width (an 80-column window)."""
        if self._layout is None or not built:
            return
        columns = [
            column
            for column in _table().tab_table.layouts[self._layout].columns
            if not (column.key == "pick" and not self._selectable)
        ]
        named = [
            i
            for i, column in enumerate(columns)
            if column.key in ("model", "model_numbered", "model_marked", "model_first")
        ]
        width = rows.scrollable_content_region.width
        if not named or width <= 0:
            return
        pad = 2 * rows.cell_padding
        others = sum(
            max(
                [cell_len(column.title)]
                + [_widest(cells[i]) for cells in built if i < len(cells)]
            )
            + pad
            for i, column in enumerate(columns)
            if i != named[0]
        )
        room = max(width - others - pad, _NAME_FLOOR)
        self._name_cut = (named[0], room)
        self._cut_names(built)

    #: The name column and the cells it has, once the names have been fitted.
    _name_cut: tuple[int, int] | None = None

    def _cut_names(self, built: list[list[object]]) -> None:
        if self._name_cut is None:
            return
        column, room = self._name_cut
        for cells in built:
            name = cells[column]
            if not isinstance(name, Text) or _widest(name) <= room:
                continue
            lines = name.split("\n")
            if self._layout == "page":  # onto its own lines, never "…" (AC79)
                cells[column] = Text("\n").join(_fold(line, room) for line in lines)
            else:
                cells[column] = Text("\n").join(
                    cut_middle(line, room) if line.cell_len > room else line
                    for line in lines
                )

    def _redraw(self) -> None:
        # A read can land before the rows are composed or after they are taken
        # down (a tab closing); there is then nothing to draw.
        found = list(self.query("#mt-rows").results(_Rows))
        if not found:
            return
        rows = found[0]
        keep = self.current()
        self._name_cut = None
        rows.clear()
        if self._layout is not None:
            # DataTable.clear keeps each column's widest cell: start from the
            # titles so a fitted (shortened) name can narrow its column.
            for column in rows.columns.values():
                column.content_width = column.label.cell_len
        visible = self._visible()
        self._digits = len(str(len(visible)))
        built = [
            self._cells(entry, position)
            for position, entry in enumerate(visible, start=1)
        ]
        self._fit_names(rows, built)
        if self._layout == "page":
            self._add_page_rows(rows, visible, built)
        else:
            for entry, cells in zip(visible, built, strict=True):
                tall = max(
                    (c.plain.count("\n") + 1 for c in cells if isinstance(c, Text)),
                    default=1,
                )
                rows.add_row(*cells, key=entry_key(entry), height=tall)
        words = _table()
        ticked = (
            words.bar_ticked.format(count=len(self._ticked)) if self._selectable else ""
        )
        self.query_one("#mt-bar", Static).update(
            Text(
                bar_line(
                    shown=len(visible),
                    total=len(self._entries),
                    filter=words.filter_labels.get(self._filter, self._filter),
                    sort=words.sort_labels.get(self._sort, self._sort),
                )
                + ticked,
                style=_colour("muted"),
            )
        )
        if keep is not None and keep in visible:
            rows.move_cursor(row=rows.get_row_index(entry_key(keep)))
        rows.mark_selection()
        if self._ruled():
            self.call_after_refresh(self._fit_head)

    def _add_page_rows(
        self,
        rows: _Rows,
        visible: Sequence[ModelCatalogEntry],
        built: Sequence[list[object]],
    ) -> None:
        """The ordered models, the line that says whose order it is, then each
        group a run leaves out, a blank row each side of its heading (AC73, AC79)."""
        spans: dict[str, Sequence[Text]] = {}
        rows.spans = spans
        width = rows.scrollable_content_region.width or 60
        blank = [""] * len(rows.columns)

        def words(key: str, said: str, role: str) -> None:
            pad = " " * rows.cell_padding
            lines = textwrap.wrap(said, width=max(width - len(pad), 20)) or [""]
            spans[key] = [Text(pad + line, style=_colour(role)) for line in lines]
            rows.add_row(*blank, key=key, height=len(lines))

        def models(keys: Collection[str]) -> None:
            for entry, cells in zip(visible, built, strict=True):
                key = entry_key(entry)
                if key in keys:
                    tall = max(
                        c.plain.count("\n") + 1 for c in cells if isinstance(c, Text)
                    )
                    rows.add_row(*cells, key=key, height=tall)

        below = {key for _, keys in self._below for key in keys}
        models({entry_key(entry) for entry in visible} - below)
        if rows.row_count and self._line:
            if not self.compact:
                words("_gap_line", "", "muted")
            words("_line", self._line, "muted")
        for head, keys in self._below:
            if not keys:
                continue
            # Also under the column names, when no model stands above (AC79).
            if not self.compact:
                words(f"_gap_{head}", "", "muted")
            words(f"_{head}", tui_design().words[head], "muted")
            if not self.compact:
                words(f"_rows_{head}", "", "muted")
            models(keys)
        # The cursor starts on a model, not on the words above the skipped ones.
        first = rows.model_row(-1, 1)
        if first is not None:
            rows.move_cursor(row=first)

    def _ruled(self) -> bool:
        return (
            self._layout is not None and _table().tab_table.layouts[self._layout].ruled
        )

    def _fit_head(self) -> None:
        """Each column name as wide as its column, so it starts where the
        column starts (OMN-26688). Nothing when the table was taken down
        before the refresh came (a tab closed at once)."""
        found = list(self.query("#mt-rows").results(DataTable))
        heads = list(self.query("#mt-head").results(Horizontal))
        if not found or not heads:
            return
        rows, head = found[0], heads[0]
        for key, column in rows.columns.items():
            for label in head.query(f"#mth-{key.value}").results(Static):
                label.styles.width = column.get_render_width(rows)
                label.styles.padding = (0, rows.cell_padding)

    @on(Input.Changed, "#mt-search")
    def _searched(self) -> None:
        self._redraw()

    # -- actions ----------------------------------------------------------
    def action_search(self) -> None:
        self.query_one("#mt-search", Input).focus()

    def action_filter(self) -> None:
        filters = _table().filters
        self._filter = filters[(filters.index(self._filter) + 1) % len(filters)]
        self._redraw()

    def action_sort(self) -> None:
        if self._layout is not None:
            return  # a tab keeps its order, so no sort is said (D10)
        sorts = _table().sorts
        self._sort = sorts[(sorts.index(self._sort) + 1) % len(sorts)]
        self._redraw()

    def action_tick(self) -> None:
        entry = self.current()
        if not self._selectable or entry is None:
            return
        key = entry_key(entry)
        if key in self._ticked:
            self._ticked.remove(key)
        else:
            self._ticked.append(key)
        self._redraw()
        self.post_message(self.Ticked(self))

    def action_details(self) -> None:
        entry = self.current()
        if entry is not None:
            page = self._layout == "page"
            self.app.push_screen(
                ModelDetailsScreen(entry, self._label(entry), page=page)
            )

    @on(DataTable.RowSelected, "#mt-rows")
    def _row_selected(self, event: DataTable.RowSelected) -> None:
        entry = self.current()
        if entry is None:
            return
        if self._selectable:
            self.action_tick()
        else:
            self.post_message(self.Chosen(entry))


class _PickerSearch(Input):
    def check_consume_key(self, key: str, character: str | None) -> bool:
        if key == "question_mark":
            return False
        return super().check_consume_key(key, character)


class _PickerRows(_Rows):
    """Type from a model row and skip the two group labels with the arrows."""

    def on_key(self, event: events.Key) -> None:
        char = event.character
        if not char or not char.isalnum():
            return
        search = self.screen.query_one("#mt-search", Input)
        search.focus()
        search.insert_text_at_cursor(char)
        event.stop()
        event.prevent_default()

    async def _on_click(self, event: events.Click) -> None:
        row = event.style.meta.get("row", -1)
        if event.style.meta.get("column") == 0 and isinstance(row, int) and row >= 0:
            key = self.coordinate_to_cell_key(Coordinate(row, 0)).row_key.value
            # A group heading or "+ Add another server" has no model to tick: the
            # click goes on to the table's own handlers, as it does in the other
            # columns (D9).
            if str(key).startswith("group:") or key == "another-server":
                return
            self.move_cursor(row=row)
            self.screen.query_one("#found", ModelTable).action_tick()
            event.stop()
            event.prevent_default()

    def _move(self, step: int) -> None:
        index = self.cursor_row + step
        while 0 <= index < self.row_count:
            key = self.coordinate_to_cell_key(Coordinate(index, 0)).row_key.value
            if not str(key).startswith("group:"):
                self.move_cursor(row=index)
                return
            index += step
        if step < 0:
            self.screen.query_one("#mt-search", Input).focus()

    def action_cursor_up(self) -> None:
        self._move(-1)

    def action_cursor_down(self) -> None:
        self._move(1)


class ProviderModelTable(ModelTable, inherit_bindings=False):
    """The provider window's searchable list. Other tables keep routing order."""

    BINDINGS = [
        Binding("space", "tick", show=False),
        Binding("slash", "search", show=False),
    ]

    class AddAnotherEndpointChosen(Message):
        pass

    DEFAULT_CSS = """
    ProviderModelTable #picker-tools { layout: horizontal; height: 1; margin-bottom: 1; }
    ProviderModelTable #mt-search { width: 1fr; height: 1; border: none; margin: 0 1 0 0; padding: 0 1; }
    ProviderModelTable #picker-filters { width: auto; height: 1; }
    ProviderModelTable #picker-filters Label { width: auto; padding-right: 1; }
    ProviderModelTable Select { width: 15; height: 1; margin-right: 1; }
    ProviderModelTable #picker-count { width: auto; color: $text-muted; }
    ProviderModelTable.-compact #picker-tools { layout: vertical; height: 2; margin-bottom: 0; }
    ProviderModelTable.-compact #mt-search { width: 100%; }
    ProviderModelTable #picker-empty { height: auto; color: $text-muted; }
    """

    _SORT_COLUMNS = {
        "model": "name",
        "context": "context",
        "price_in": "input",
        "price_out": "output",
    }

    def __init__(self, *, local: bool) -> None:
        super().__init__(selectable=True, id="found", layout="found")
        self.local = local
        self.saved: set[str] = set()
        self._show = "all"
        self._column_widths: dict[str, int] = {}

    def compose(self) -> ComposeResult:
        words = tui_design().words
        with Container(id="picker-tools"):
            yield _PickerSearch(
                placeholder=words["picker_search"],
                id="mt-search",
                select_on_focus=False,
            )
            with Horizontal(id="picker-filters"):
                yield Label(words["picker_sort"])
                yield Select(
                    [(label, key) for key, label in _table().sort_labels.items()],
                    value="name",
                    allow_blank=False,
                    compact=True,
                    id="picker-sort",
                )
                yield Label(words["picker_show"])
                yield Select(
                    [
                        (words["picker_filter_" + key], key)
                        for key in ("all", "free", "tools", "vision", "reason")
                    ],
                    value="all",
                    allow_blank=False,
                    compact=True,
                    id="picker-show",
                )
                yield Static("", id="picker-count")
        yield Static("", id="picker-empty", markup=False)
        # ModelTable's layout mount also installs its row painter.
        yield Static("", id="mt-bar")
        yield Horizontal(id="mt-head")
        yield _PickerRows(id="mt-rows", cursor_type="row", cell_padding=0)

    def _visible(self) -> list[ModelCatalogEntry]:
        terms = self.query_one("#mt-search", Input).value.casefold().split()

        def matches(entry: ModelCatalogEntry) -> bool:
            if self._show == "free":
                if (
                    entry.input_usd_per_million != 0
                    or entry.output_usd_per_million != 0
                ):
                    return False
            elif self._show != "all" and not any(
                key.casefold() == self._show and value == "yes"
                for key, value in entry.capabilities.items()
            ):
                return False
            blob = _search_blob(entry, self._label(entry))
            return all(term in blob for term in terms)

        return sorted(
            (e for e in self.entries if matches(e)),
            key=lambda e: (
                entry_key(e) not in self.saved,
                e.model_id.casefold()
                if self._sort == "name"
                else _sort_key(e, self._sort),
            ),
        )

    @on(Select.Changed)
    def _choice_changed(self, event: Select.Changed) -> None:
        value = event.value
        if not isinstance(value, str):
            return
        if event.select.id == "picker-sort":
            self._sort = value
        else:
            self._show = value
        self._redraw()

    @on(DataTable.HeaderSelected, "#mt-rows")
    def _sort_header(self, event: DataTable.HeaderSelected) -> None:
        sort = self._SORT_COLUMNS.get(str(event.column_key.value))
        if sort:
            self.query_one("#picker-sort", Select).value = sort

    @on(Input.Submitted, "#mt-search")
    def _search_done(self) -> None:
        self.focus_rows()

    def action_details(self) -> None:
        entry = self.current()
        if entry is not None:
            self.app.push_screen(
                ModelDetailsScreen(entry, self._label(entry), picker=True)
            )

    @on(DataTable.RowSelected, "#mt-rows")
    def _row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        event.prevent_default()
        if event.row_key.value == "another-server":
            self.post_message(self.AddAnotherEndpointChosen())
        else:
            self.action_details()

    def _row_cells(self, key: str, selected: bool) -> list[object] | None:
        entry = self._by_key.get(key)
        if entry is None:
            return None
        return self._picker_cells(entry, selected=selected)

    def _picker_name(self, entry: ModelCatalogEntry, *, selected: bool) -> Text:
        """The provider's name and the full id under it, broken to the column
        here so the row is as tall as its lines and nothing is cut (AC85,
        AC110). One cell is kept free, so a long id never touches its context."""
        named = _name_text(
            entry, "" if selected else _colour("foreground"), server=False
        )
        room = getattr(self, "_column_widths", {}).get("model")
        if not room or room < 3:
            return _folded(named)
        return Text("\n").join(_fold(line, room - 1) for line in named.split("\n"))

    def _picker_cells(
        self, entry: ModelCatalogEntry, *, selected: bool
    ) -> list[object]:
        key = entry_key(entry)
        status = ""
        if key in self.saved:
            status = _picker_status(entry, short=True)
        caps = [c.lower() for c, v in entry.capabilities.items() if v == "yes"]
        cells: dict[str, Text | Padding | str] = {
            "pick": prefix(selected)
            + (
                _table().tab_table.ticked
                if key in self._ticked
                else _table().tab_table.unticked
            ),
            # One cell kept free, so a long id never touches its context (AC85).
            "model": Padding(self._picker_name(entry, selected=selected), (0, 1, 0, 0)),
            "context": picker_context(entry.context_tokens),
            "capabilities": Padding(
                # Amendment 23, item 42: unknown capabilities read "-".
                Text(", ".join(caps) or _table().unknown_mark, overflow="fold"),
                (0, 1, 0, 0),
            ),
            "status": Text(
                status,
                style=_colour("success" if entry.status == "ready" else "warning"),
            ),
        }
        for column, output in (("price_in", False), ("price_out", True)):
            price = price_in_words(entry, output=output)
            whole, _, _fraction = price.partition(".")
            cells[column] = (
                " " * max(0, self._price_digits[column] - cell_len(whole)) + price
            )
        return [cells[col] for col in self._column_widths]

    def _fit(
        self,
        rows: DataTable[object],
        labels: Mapping[str, str],
        *,
        compact: bool,
        visible: Sequence[ModelCatalogEntry],
    ) -> dict[str, int]:
        """Each column its widest cell or title and one free cell, so no two
        columns touch and a row stays one line (operator 2026-12-05); the
        name takes the rest. The scroll bar's cells stay free (AC85)."""
        gap = 2  # titles read apart: "Context  In $/1M"
        cells: dict[str, list[str]] = {
            "context": [picker_context(e.context_tokens) for e in visible],
            "price_in": [price_in_words(e, output=False) for e in visible],
            "price_out": [price_in_words(e, output=True) for e in visible],
            "status": [
                _picker_status(e, short=True)
                for e in visible
                if entry_key(e) in self.saved
            ],
        }
        if not compact:
            cells["capabilities"] = [
                ", ".join(c.lower() for c, v in e.capabilities.items() if v == "yes")
                or _table().unknown_mark
                for e in visible
            ]
        widths = {"pick": 6, "model": 0}
        for column in ("context", "price_in", "price_out", "capabilities", "status"):
            if column not in cells:
                continue
            widest = max(map(cell_len, cells[column]), default=0)
            if column.startswith("price_"):  # aligned on the point
                whole = self._price_digits[column]
                widest = max(
                    (
                        whole + cell_len(c) - cell_len(c.split(".")[0])
                        for c in cells[column]
                    ),
                    default=0,
                )
            widths[column] = max(widest, cell_len(labels[column])) + gap
        bar = rows.styles.scrollbar_size_vertical
        room = rows.size.width - bar - sum(widths.values())
        if room < _PICKER_NAME_ROOMY:  # a tight window: one free cell, not two
            for column in widths.keys() - {"pick", "model"}:
                widths[column] -= 1
                room += 1
        if room < _PICKER_NAME_LEAST and "capabilities" in widths:
            # Only when the name is at its least do the capabilities give way.
            give = min(
                _PICKER_NAME_LEAST - room, widths["capabilities"] - _PICKER_CAPS_LEAST
            )
            widths["capabilities"] -= max(give, 0)
            room += max(give, 0)
        widths["model"] = max(12, room)
        return widths

    def _redraw(self) -> None:
        rows = self.query_one("#mt-rows", _PickerRows)
        if not rows.is_mounted:
            return
        previous = self.current()
        compact = self.app.size.width < 100
        self.set_class(compact, "-compact")
        words = tui_design().words
        self._price_digits = {
            key: max(
                (
                    cell_len(price_in_words(e, output=key == "price_out").split(".")[0])
                    for e in self.entries
                ),
                default=0,
            )
            for key in ("price_in", "price_out")
        }
        self._by_key = {entry_key(e): e for e in self.entries}
        rows.clear(columns=True)
        # Keyed by column name: wider than the layout's own keys.
        labels: dict[str, str] = {
            c.key: c.title for c in _table().tab_table.layouts["found"].columns
        }
        labels["status"] = words["picker_status"]
        labels["model"] = words["picker_name"]
        for column, label in labels.items():
            if self._SORT_COLUMNS.get(column) == self._sort:
                labels[column] = words["picker_sorted"].format(column=label)
        self._column_widths = widths = self._fit(
            rows, labels, compact=compact, visible=self._visible()
        )
        for column, width in widths.items():
            rows.add_column(Text(labels[column]), key=column, width=width)
        visible = self._visible()
        group = None
        first_key = None
        for entry in visible:
            key = entry_key(entry)
            mine = key in self.saved
            if mine != group:
                group = mine
                heading = words["picker_your_models" if mine else "picker_all_models"]
                rows.add_row(
                    "",
                    Text("\n" + heading + "\n", style="bold"),
                    key="group:" + str(mine),
                    height=3,
                )
            rows.add_row(
                *self._picker_cells(entry, selected=False), key=key, height=None
            )
            first_key = first_key or key
        if self.local:
            rows.add_row(
                "", Text(words["add_another_server"]), key="another-server", height=None
            )
        selected_key = entry_key(previous) if previous else None
        target = selected_key if selected_key in rows.rows else first_key
        if target:
            rows.move_cursor(row=rows.get_row_index(target))
        rows.mark_selection()
        self.query_one("#picker-count", Static).update(
            words["picker_count"].format(shown=len(visible), total=len(self.entries))
        )
        empty = self.query_one("#picker-empty", Static)
        empty.display = not visible
        if not visible:
            text = self.query_one("#mt-search", Input).value
            empty.update(
                words["picker_no_match"].format(text=text)
                if text
                else words["picker_no_filter_match"]
            )


#: The least the name keeps before the capabilities give way, and the least
#: the capabilities keep (they fold beyond it). The name folds first: the
#: capabilities stay on one line (operator 2026-12-05, review F1).
_PICKER_NAME_LEAST = 12
#: Below this much room for the name, columns keep one free cell, not two.
_PICKER_NAME_ROOMY = 24
_PICKER_CAPS_LEAST = 14


def _picker_status(entry: ModelCatalogEntry, *, short: bool = False) -> str:
    """The status in the design's words; short, one line, for the list."""
    word = _picker_status_word(entry)
    words = tui_design().words
    return words.get(word + "_short", words[word]) if short else words[word]


def _picker_status_word(entry: ModelCatalogEntry) -> str:
    reason = (entry.status_reason or "").casefold()
    if entry.status == "failed" and (
        re.search(r"\b401\b|\bunauthorized\b|\binvalid_api_key\b", reason)
        or ("key" in reason and ("refus" in reason or "invalid" in reason))
    ):
        return "picker_status_refused"
    state = "untested" if entry.status == "listed" else entry.status
    return "picker_status_" + state


def _detail_rows(
    entry: ModelCatalogEntry,
    provider_label: str,
    *,
    page: bool = False,
    picker: bool = False,
) -> list[tuple[str, str]]:
    """Each row's name and words come from tui_design.yaml (model_table.details)."""
    source = entry.sources
    unknown = _table().unknown_mark
    say = _table().details

    def priced(value: Decimal | None) -> str:
        return _money(value) if value is not None else unknown

    def sourced(text: str, field: str) -> str:
        return f"{text}  ({source[field]})" if field in source else text

    def token_price(value: Decimal | None, field: str) -> str:
        text = f"{priced(value)} {say['per_million']}"
        if value is None:
            return text
        # Older entries kept one source for both prices, even when it was mixed.
        if field not in source and " + " not in source.get("price", ""):
            return sourced(text, "price")
        return sourced(text, field)

    context = picker_context if picker else context_text
    rows = [
        (say["provider"], provider_label),
        *([(say["server"], entry.server_url)] if entry.server_url else []),
        (say["model"], entry.model_id),
        (say["name"], sourced(entry.display_name, "name")),
        (say["runs"], _table().deployment[entry.deployment].text),
        (say["context"], sourced(context(entry.context_tokens), "context")),
        (
            say["max_output"],
            sourced(context(entry.max_output_tokens), "max_output"),
        ),
        (say["input"], token_price(entry.input_usd_per_million, "input")),
        (say["output"], token_price(entry.output_usd_per_million, "output")),
        (
            say["cache_read"],
            sourced(priced(entry.cache_read_usd_per_million), "cache_read"),
        ),
        (
            say["cache_write"],
            sourced(priced(entry.cache_write_usd_per_million), "cache_write"),
        ),
    ]
    if entry.tiered_price:
        rows.append((say["pricing"], sourced(say["tiered"], "pricing")))
    for label, state in entry.capabilities.items():
        rows.append((label, sourced(say.get(state, unknown), f"capability.{label}")))
    if page:  # the Models page's words
        rows.append((say["status"], row_status(entry)[1]))
    else:
        rows.append((say["status"], _table().status[entry.status].text))
    # A provider's own text is never shown, on any screen (D6).
    if entry.status in ("failed", "unavailable") and (page or entry.status_reason):
        rows.append((say["why"], tui_design().words[why_word(entry)]))
    if entry.metadata_fetched_at:
        stale = f"  {say['stale']}" if entry.metadata_stale else ""
        rows.append(
            (
                say["metadata"],
                say["fetched"].format(at=entry.metadata_fetched_at) + stale,
            )
        )
    return rows


class ModelDetailsScreen(ModalScreen[None]):
    """Everything known about one model, with where each value came from."""

    CSS = """
    /* A flat dimmed margin like the picker window's; the page beneath does
       not show through (A23 f4, item 3). */
    ModelDetailsScreen { align: center middle; background: $background-darken-1; }
    #md { width: 96%; max-width: 80; height: auto; max-height: 90%; border: round $accent; border-title-color: $accent; border-title-style: bold; padding: 1 2; background: $panel; }
    #md Horizontal { height: auto; }
    #md .mdv { width: 1fr; height: auto; }
    #md .mdk { width: 14; color: $text-muted; }
    ModelDetailsScreen.-page #md-title { margin-bottom: 1; }
    """
    BINDINGS = [
        Binding("escape,d,i,q", "close", tui_design().words["button_close"]),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        if self._picker:
            self.app.push_screen("picker_keys")

    def __init__(
        self,
        entry: ModelCatalogEntry,
        provider_label: str,
        *,
        picker: bool = False,
        page: bool = False,
    ) -> None:
        super().__init__(classes="-page" if page else "")
        self._entry = entry
        self._label = provider_label
        self._picker = picker
        self._page = page

    def compose(self) -> ComposeResult:
        # Scrolls: on a small terminal the rows are taller than the screen.
        with VerticalScroll(id="md"):
            yield Label(
                Text(_table().details["title"], style=f"bold {_colour('primary')}"),
                id="md-title",
            )
            details = _detail_rows(
                self._entry, self._label, page=self._page, picker=self._picker
            )
            if self._picker:
                words = tui_design().words
                details = [
                    (key, value)
                    for key, value in details
                    if key not in (_table().details["why"], _table().details["status"])
                ]
                entry = self._entry
                description = words["picker_description_" + entry.deployment].format(
                    name=entry.display_name, provider=self._label
                )
                details.insert(0, (words["picker_description"], description))
                details.append((_table().details["status"], _picker_status(entry)))
            for key, value in details:
                with Horizontal():
                    yield Static(key, classes="mdk")
                    yield Static(value, classes="mdv", markup=False)

    def on_mount(self) -> None:
        box = self.query_one("#md", VerticalScroll)
        # The window says which model it is about (A23 f4, item 3).
        box.border_title = self._entry.display_name or self._entry.model_id
        box.focus()

    def action_close(self) -> None:
        self.dismiss(None)
