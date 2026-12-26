# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An input that says, while it is empty, as much as it has room for (OMN-26620 AC2)."""

from __future__ import annotations

from collections.abc import Sequence

from rich.cells import cell_len
from rich.text import Text
from textual.widgets import Input

from omnimarket.nodes.node_onex_setup_effect.cli_model_table import cut_middle

_PLACE = "{example}"


class OfferingInput(Input):
    #: The same offer in fewer and fewer words, with a place for the example.
    _offers: Sequence[str] = ()
    _example = ""

    def offer(self, offers: Sequence[str], example: str = "") -> None:
        """Say the longest of these that has room, also after a new window size."""
        self._offers, self._example = offers, example
        self._say_offer()

    def on_resize(self) -> None:
        self._say_offer()

    def _say_offer(self) -> None:
        if not self._offers:
            return
        room = self.content_size.width - 1  # the cursor stands behind the text
        whole = [words.replace(_PLACE, self._example) for words in self._offers]
        fits = next((words for words in whole if cell_len(words) <= room), None)
        if fits is None:  # a very long file name is cut, never the words around it
            shortest = self._offers[-1]
            left = max(1, room - cell_len(shortest.replace(_PLACE, "")))
            example = cut_middle(Text(self._example), left).plain
            fits = shortest.replace(_PLACE, example)
        self.placeholder = fits


__all__ = ["OfferingInput"]
