# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The words of the Delegation page (OMN-26620 AC26, D+ page 04).

Every word and glyph comes from tui_design.yaml through ``say``.
"""

from __future__ import annotations

from collections.abc import Callable

from rich.cells import cell_len, set_cell_size
from rich.text import Text

Say = Callable[..., str]
Style = Callable[[str], str]

#: The switch's inside, its word and its knob.
_INSIDE = 12
_WORD = 6


def switch_box(
    on: bool | None,
    word: str,
    say: Say,
    style: Style,
    *,
    phase: int | None = None,
    toward_on: bool = True,
) -> Text:
    """Claude Code's switch: drawn in outline, so no tint can sit behind it.
    While it runs (``phase`` given) the knob slides to and fro, from the side
    it leaves, with no word (operator 2026-12-05)."""
    top_left, top_right, bottom_left, bottom_right, flat, side = list(say("model_box"))
    knob = say("switch_knob")
    if on is None and phase is not None:
        span = _INSIDE - cell_len(knob) - 1
        turn = phase % (2 * (span - 1))
        at = 1 + (turn if turn < span else 2 * (span - 1) - turn)
        at = at if toward_on else span + 1 - at
        inside = " " * at + knob
        colour = style("primary")
        text = Text(top_left + flat * _INSIDE + top_right + "\n", style=colour)
        text.append(side + set_cell_size(inside, _INSIDE) + side + "\n", colour)
        text.append(bottom_left + flat * _INSIDE + bottom_right, colour)
        return text
    if on is True:
        inside = " " + set_cell_size(word, _WORD) + knob + " "
    elif on is False:
        padded = " " * max(_WORD - cell_len(word), 0) + word
        inside = " " + knob + padded + " "
    else:
        inside = word.center(_INSIDE)
    colour = style("success" if on else "muted")
    text = Text(top_left + flat * _INSIDE + top_right + "\n", style=colour)
    text.append(side + set_cell_size(inside, _INSIDE) + side + "\n", f"bold {colour}")
    text.append(bottom_left + flat * _INSIDE + bottom_right, colour)
    return text
