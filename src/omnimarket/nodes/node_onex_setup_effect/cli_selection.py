# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one selection style every list of the onex TUI uses (OMN-26620 AC25).

The selected row is tinted across its width and bold, with no solid fill, and
a status in the row keeps its own colour. The share of the accent in the tint is
``selection.tint`` in tui_design.yaml. Since the operator's 2026-12-05 pick the
row also carries ``selection.bar`` in the accent at its left edge, drawn where
the row's tint starts, so every list gets it from one place.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.color import Color
from textual.coordinate import Coordinate
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import DataTable, OptionList
from textual.widgets.option_list import Option

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

#: The CSS class of a list drawn in this style.
SELECT = "onex-select"
#: The theme variable that holds the tint.
TINT = "select-tint"
#: The cells every row is set in from the list's edge.
INDENT = "  "


def tint(accent: str, surface: str) -> str:
    """The selected row's colour: the accent at the design's share over the surface."""
    share = tui_design().selection.tint
    blended = Color.parse(surface).blend(Color.parse(accent), share, alpha=1.0)
    return blended.hex6


def prefix(selected: bool) -> str:
    """What a row starts with: the same space selected or not; the bar is drawn
    over its first cell where the row is tinted (``with_bar``)."""
    del selected
    return INDENT


def with_bar(widget: Widget, strip: Strip) -> Strip:
    """A line of a list: on the tinted row, the bar in the accent on the tint, in
    the row's first cell when it is a space, else in the margin cell before it."""
    variables = widget.app.theme_variables
    tinted, accent = variables.get(TINT), variables.get("accent")
    if not tinted or not accent:
        return strip
    wanted = Color.parse(tinted).hex6.lower()
    segments = list(strip)
    margin: int | None = None
    for at, segment in enumerate(segments):
        if not segment.text or segment.control:
            continue
        ground = segment.style.bgcolor if segment.style else None
        if ground is None or ground.triplet is None:
            return strip
        if ground.triplet.hex.lower() != wanted:
            if segment.text.strip():
                return strip  # a row that is not tinted
            margin = at  # the list's own margin before the row
            continue
        mark = Segment(
            tui_design().selection.bar,
            Style(color=Color.parse(accent).rich_color, bgcolor=ground),
        )
        if segment.text[0] == " ":
            rest = Segment(segment.text[1:], segment.style)
            parts = [mark, *([rest] if rest.text else [])]
            return Strip(
                [*segments[:at], *parts, *segments[at + 1 :]], strip.cell_length
            )
        if margin is None:
            return strip
        before = segments[margin]
        lead = Segment(before.text[:-1], before.style)
        parts = [*([lead] if lead.text else []), mark]
        return Strip(
            [*segments[:margin], *parts, *segments[margin + 1 :]], strip.cell_length
        )
    return strip


#: The tint an ANSI theme gives: none; the row is reverse video instead.
ANSI_TINT = "ansi_default"
#: The selected row in an ANSI theme: the terminal's own colours, swapped, so
#: it reads on a light terminal and a dark one alike (Amendment 23, item 43).
_REVERSED = Style(bold=True, reverse=True)


def _reversed(strip: Strip, accent: str | None, bar: bool) -> Strip:
    """The selected row's line in an ANSI theme: every cell in the terminal's
    own colours swapped, none of the row's own, and on its first line the bar
    in the accent on the terminal's ground."""
    out = [
        segment
        if segment.control
        else Segment(
            segment.text,
            _REVERSED + Style(meta=segment.style.meta if segment.style else None),
        )
        for segment in strip
    ]
    if bar and accent and out and out[0].text[:1] == " ":
        head = out[0]
        mark = Segment(
            tui_design().selection.bar, Style(color=Color.parse(accent).rich_color)
        )
        out[0:1] = [
            mark,
            *([Segment(head.text[1:], head.style)] if head.text[1:] else []),
        ]
    return Strip(out, strip.cell_length)


if TYPE_CHECKING:
    # To the type checker a mixin on a widget is a widget; at run time it must
    # stay a plain class, or Textual's collection of component classes stops
    # at it and the list under it loses its own.
    _RowBarBase = Widget
else:
    _RowBarBase = object


class RowBar(_RowBarBase):
    """A list whose selected row carries the bar (2026-12-05): on the row's
    first line only, and not while the list is scrolled sideways, where the
    row's own left edge is out of sight (review 2026-12-05)."""

    def render_line(self, y: int) -> Strip:
        strip: Strip = super().render_line(y)
        variables = self.app.theme_variables
        if variables.get(TINT) == ANSI_TINT:
            selected, first = self._row_at(y)
            if not selected:
                return strip
            bar = first and not getattr(self, "scroll_x", 0)
            return _reversed(strip, variables.get("accent"), bar)
        if getattr(self, "scroll_x", 0):
            return strip
        if isinstance(self, OptionList):
            try:
                _, line = self._lines[self.scroll_offset.y + y]
            except IndexError:
                return strip
            if line:  # a later line of a row that wraps
                return strip
        return with_bar(self, strip)

    def _row_at(self, y: int) -> tuple[bool, bool]:
        """Whether line ``y`` belongs to the selected row, and is its first."""
        if isinstance(self, OptionList):
            try:
                index, line = self._lines[self.scroll_offset.y + y]
            except IndexError:
                return False, False
            return index == self.highlighted, not line
        if isinstance(self, DataTable):
            if not (self.show_cursor and self.cursor_type == "row" and self.row_count):
                return False, False
            fixed = self.header_height if self.show_header else 0
            for at in range(self.fixed_rows):
                fixed_key = self._row_locations.get_key(at)
                if fixed_key is not None:
                    fixed += self.get_row_height(fixed_key)
            if y >= fixed:
                y += self.scroll_offset.y
            try:
                key, line = self._get_offsets(y)
            except LookupError:
                return False, False
            if key == self._header_row_key:
                return False, False
            return self.get_row_index(key) == self.cursor_row, not line
        return False, False


def selection_css() -> str:
    """The style, once, for the app's stylesheet.

    A theme variable, not a colour, so a new theme restyles every list.
    """
    chosen = f"{{ background: ${TINT}; color: $foreground; text-style: bold; }}"
    lists = (
        "> .option-list--option-highlighted",
        "> .datatable--cursor",
    )
    selectors = ", ".join(
        f".{SELECT}{state} {part}" for state in ("", ":focus") for part in lists
    )
    return f"""
    {selectors} {chosen}
    .{SELECT} > .option-list--option-hover, .{SELECT} > .datatable--hover {{ background: transparent; }}
    .{SELECT}:focus {{ background-tint: transparent; }}
    .{SELECT}.-name-bold > .datatable--cursor, .{SELECT}.-name-bold:focus > .datatable--cursor {{ text-style: none; }}
    .agent-row.-current {chosen}
    CommandList > .option-list--option-highlighted, CommandList:focus > .option-list--option-highlighted {chosen}
    """


def _marked(label: str | Text, selected: bool) -> Text:
    if isinstance(label, Text):  # a styled row keeps its colours
        return Text.assemble(prefix(selected), label)
    return Text(f"{prefix(selected)}{label}")


class SelectList(RowBar, OptionList):
    """A list of plain labels with the marker in front of the highlighted one."""

    def __init__(
        self, labels: Mapping[str, str | Text] | None = None, *, id: str | None = None
    ) -> None:
        self._labels = dict(labels or {})
        super().__init__(*self._marked_options(), id=id, classes=SELECT)

    def _marked_options(self) -> list[Option]:
        return [
            Option(_marked(label, False), id=key) for key, label in self._labels.items()
        ]

    def set_labels(self, labels: Mapping[str, str | Text]) -> None:
        # Emptied first: clearing moves the highlight, which redraws by label.
        self._labels = {}
        self.clear_options()
        self._labels = dict(labels)
        self.add_options(self._marked_options())

    def watch_highlighted(self, highlighted: int | None) -> None:
        super().watch_highlighted(highlighted)
        for at, label in enumerate(self._labels.values()):
            self.replace_option_prompt_at_index(at, _marked(label, at == highlighted))


class SelectTable(RowBar, DataTable[object]):
    """A row table in the selection style.

    Its owner sets ``painter``: a row's cells, selected or not, by row key.
    A cell with a colour of its own keeps it on the selected row.
    """

    painter: Callable[[str, bool], list[object] | None] | None = None
    _marked_key: str | None = None

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            cursor_foreground_priority="renderable",
            cursor_background_priority="css",
            **kwargs,
        )
        self.add_class(SELECT)

    def mark_selection(self) -> None:
        """Draw the row left and the row under the cursor again."""
        if self.painter is None or not self.row_count:
            return
        if not self.is_valid_coordinate(self.cursor_coordinate):
            return
        key = self.coordinate_to_cell_key(self.cursor_coordinate).row_key.value
        for row in dict.fromkeys((self._marked_key, key)):
            if row is None or row not in self.rows:
                continue
            cells = self.painter(row, row == key)
            if cells is None:
                continue
            for column, value in zip(list(self.columns), cells, strict=True):
                self.update_cell(row, column, value)
        self._marked_key = key

    def watch_cursor_coordinate(
        self, old_coordinate: Coordinate, new_coordinate: Coordinate
    ) -> None:
        super().watch_cursor_coordinate(old_coordinate, new_coordinate)
        self.mark_selection()
