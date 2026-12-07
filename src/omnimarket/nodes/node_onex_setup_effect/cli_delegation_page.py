# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The words of the Delegation page (OMN-26620 AC26, D+ page 04).

Every word and glyph comes from tui_design.yaml through ``say``.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

from rich.cells import cell_len, set_cell_size
from rich.text import Text

Say = Callable[..., str]
Style = Callable[[str], str]

#: The switch's inside, its word and its knob.
_INSIDE = 12
_WORD = 6
#: A recent task's columns: time, model and saving; the title takes the rest.
_TIME, _MODEL, _SAVED = 5, 14, 5
_TITLE_FLOOR = 8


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


def today(
    handled: int | None,
    kept: int | None,
    saved: Decimal | None,
    *,
    say: Say,
    style: Style,
    width: int,
    bar: bool,
) -> Text:
    """Today's tasks and saving, with the share your models handled."""
    if handled is None or kept is None:
        return Text(say("config_not_measured"), style=style("muted"))
    strong, muted = style("foreground"), style("muted")
    text = Text()
    text.append(str(handled), f"bold {strong}")
    text.append(" " + say("deleg_handled"), muted)
    text.append("   ")
    text.append(str(kept), f"bold {strong}")
    text.append(" " + say("deleg_kept"), muted)
    text.append("   ")
    if saved is None:
        text.append(say("deleg_saved_unknown"), muted)
    else:
        text.append(say("model_saved", amount=f"${saved:.2f}"), f"bold {strong}")
    if bar and handled + kept > 0:
        filled = round(width * handled / (handled + kept))
        text.append("\n\n")
        text.append(say("deleg_bar_filled") * filled, style("accent"))
        text.append(say("deleg_bar_empty") * (width - filled), style("border"))
        left, right = say("deleg_your_models"), say("deleg_claude")
        gap = max(width - cell_len(left) - cell_len(right), 1)
        text.append("\n" + left + " " * gap + right, muted)
    return text


def _cut(words: str, room: int, say: Say) -> str:
    if cell_len(words) <= room:
        return set_cell_size(words, room)
    mark = say("deleg_cut")
    return set_cell_size(words, room - cell_len(mark)).rstrip() + mark


def recent_row(
    time: str,
    title: str,
    model: str,
    ok: bool,
    saved: Decimal | None,
    *,
    width: int,
    say: Say,
    style: Style,
) -> Text:
    """One recent task on one line, long names cut."""
    fixed = _TIME + 2 + 2 + _MODEL + 1 + 1 + 1 + _SAVED
    room = max(width - fixed, _TITLE_FLOOR)
    cut = _cut(title, room, say)
    # Padding after a cut title keeps the next column apart.
    cut = cut + " " * max(room - cell_len(cut), 0)
    text = Text(no_wrap=True)
    text.append(set_cell_size(time, _TIME), style("muted"))
    text.append("  " + cut + "  ")
    text.append(_cut(model, _MODEL, say), style("muted"))
    text.append(" ")
    text.append(
        say("deleg_ok" if ok else "deleg_failed"), style("success" if ok else "error")
    )
    amount = say("deleg_no_saving") if saved is None else f"${saved:.2f}"
    text.append(" " + amount.rjust(_SAVED))
    return text
