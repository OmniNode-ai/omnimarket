# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The header text of the onex TUI (OMN-26620)."""

from __future__ import annotations

from collections.abc import Callable

from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect.cli_theme import style
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    ModelTuiDesign,
)

__all__ = ["HandlerSetupHeaderText"]


class HandlerSetupHeaderText:
    """The two header rows: wordmark with the version, then model and folder."""

    def handle(
        self,
        design: ModelTuiDesign,
        model: str | None,
        width: int,
        version: str,
        folder_name: Callable[[int], str],
    ) -> Text:
        """``folder_name`` gives the folder's name, cut to the room that is left."""
        mark = design.wordmark
        found = version.split("+")[0]
        shown = design.header.version.format(version=found) if found else ""
        detail = model or ""
        first, second = design.header.lines
        if not detail:  # nothing known yet: no slot, no separator before the folder
            second = second.replace(design.header.model_slot, "")
        template_room = len(second.format(mark=mark.rows[1], model=detail, folder=""))
        folder = folder_name(max(width - template_room - 2, 0))
        text = Text(no_wrap=True, overflow="crop")
        text.append(first.format(mark=mark.rows[0], version=shown) + "\n", style="")
        text.append(second.format(mark=mark.rows[1], model=detail, folder=folder))
        text.stylize(style(mark.style, "bold"), 0, len(mark.rows[0]))
        start = len(first.format(mark=mark.rows[0], version=shown)) + 1
        text.stylize(style(mark.style, "bold"), start, start + len(mark.rows[1]))
        text.stylize(
            style("muted"),
            len(mark.rows[0]) + 3,
            len(first.format(mark=mark.rows[0], version=shown)),
        )
        return text
