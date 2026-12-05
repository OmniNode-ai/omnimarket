# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one selection style every list of the onex TUI uses (OMN-26620 AC25).

The selected row is tinted across its width and bold. It has no marker and no
solid fill, and a status in the row keeps its own colour. The share of the
accent in the tint is ``selection.tint`` in tui_design.yaml.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from rich.text import Text
from textual.color import Color
from textual.coordinate import Coordinate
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
    """What a row starts with: the same space selected or not, as AC25 marks a row
    by its tint alone."""
    del selected
    return INDENT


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


class SelectList(OptionList):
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


class SelectTable(DataTable[object]):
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
