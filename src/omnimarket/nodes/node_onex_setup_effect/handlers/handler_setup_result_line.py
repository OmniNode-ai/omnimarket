# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the one line of a finished task says in a small window of the onex TUI
(OMN-26620 AC199, AC218, AC251)."""

from __future__ import annotations

import re
from typing import Final

from rich.cells import cell_len
from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect.cli_model_table import cut_middle
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_result_line import (
    ModelSetupResultLine,
    ModelSetupResultLinePart,
    ModelSetupResultLineSaid,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

__all__ = ["HandlerSetupResultLine"]

#: The usual words for a place and the short ones, the most exact first.
_SHORT: Final = (
    ("went_to_cloud", "line_to_cloud"),
    ("went_to_more", "line_to_more"),
    ("went_to_two", "line_to_two"),
    ("went_to", "line_to"),
)


class HandlerSetupResultLine:
    """Fit the facts of a finished task into one line. It reads nothing."""

    #: The least that is shown of the name of a model, or of a place in the usual words.
    _NAME = 8
    #: The least of the name of a provider in the short words, where two share the line.
    _PROVIDER = 4

    def handle(self, facts: ModelSetupResultLine) -> ModelSetupResultLineSaid:
        """What has no room is left out: the run's name, then what was saved. When the
        shortest name of the model still makes no room for the tokens, the cost and the
        place are said in short words; only where that is not enough either do the tokens
        go. Then the names are cut in their middle, the model's before the place. Where
        the text went is never left out."""
        said = {
            "done": f"{tui_design().glyphs.done} {self._word('card_done')}",
            "model": facts.model,
            "tokens": facts.tokens and self._word("run_tokens", tokens=facts.tokens),
            "seconds": ""
            if facts.seconds is None
            else self._word("run_seconds", seconds=f"{facts.seconds:.1f}"),
            "cost": facts.cost or self._word("run_cost_unmeasured"),
            "saved": facts.saved and self._word("line_saved", saved=facts.saved),
            "place": facts.place,
            "run": facts.run and self._word("card_run", run=facts.run),
        }
        spare = max(cell_len(facts.model) - self._NAME, 0)
        for least in ("run", "saved"):
            if self._over(said, facts.width) > 0:
                said[least] = ""
        if said["tokens"] and self._over(said, facts.width) > spare:
            said = self._shorter(said, facts, spare)
        for name in ("model", "place"):  # each keeps its two ends
            if (over := self._over(said, facts.width)) > 0:
                whole = cell_len(said[name])
                said[name] = self._cut(
                    said[name], max(whole - over, min(whole, self._NAME))
                )
        colours = {
            "done": "success",
            "model": "info",
            "cost": facts.cost_colour,
            "saved": facts.saved_colour,
            "place": "accent",
            "run": "muted",
        }
        return ModelSetupResultLineSaid(
            parts=tuple(
                ModelSetupResultLinePart(
                    words=words, colour=colours.get(fact, "foreground")
                )
                for fact, words in said.items()
                if words
            )
        )

    def _shorter(
        self, said: dict[str, str], facts: ModelSetupResultLine, spare: int
    ) -> dict[str, str]:
        """``said`` with the cost and the place in short words, and the names of the
        providers cut where they must be; without the tokens where even that is too long."""
        short = {**said, "cost": facts.cost or self._word("line_cost_unmeasured")}
        template, names = self._short_place(facts.place)
        rooms: dict[str, int] = {
            name: cell_len(names[name])
            for name in ("provider", "other")
            if name in names
        }
        while template:
            cut = {name: self._cut(names[name], room) for name, room in rooms.items()}
            short["place"] = self._word(template, **{**names, **cut})
            longest = max(rooms, key=rooms.__getitem__, default="")
            if (
                self._over(short, facts.width) <= spare
                or rooms.get(longest, 0) <= self._PROVIDER
            ):
                break
            rooms[longest] -= 1
        if self._over(short, facts.width) > spare:
            return {**said, "tokens": ""}
        return short

    @staticmethod
    def _short_place(place: str) -> tuple[str, dict[str, str]]:
        """The short words that say the same as ``place``, and the names in it."""
        for usual, short in _SHORT:
            words = re.escape(str(tui_design().words[usual]))
            found = re.fullmatch(re.sub(r"\\{(\w+)\\}", r"(?P<\1>.+)", words), place)
            if found:
                return short, found.groupdict()
        return "", {}

    @staticmethod
    def _cut(name: str, room: int) -> str:
        whole = cell_len(name) <= room
        return name if whole else cut_middle(Text(name), room).plain

    @staticmethod
    def _over(said: dict[str, str], width: int) -> int:
        """How many cells the line is too long."""
        between = str(tui_design().words["hint_separator"])
        return cell_len(between.join(words for words in said.values() if words)) - width

    @staticmethod
    def _word(key: str, **values: str) -> str:
        return str(tui_design().words[key]).format(**values)
