# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The words and chart of the Dashboard page (OMN-26620 AC26, D+ page 05).

Every word and glyph comes from tui_design.yaml through ``say``; a figure that
was not measured is said so and never drawn as zero.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal

from rich.cells import cell_len
from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiDay,
)

Say = Callable[..., str]
Style = Callable[[str], str]

#: A day's column is at least this wide; its bar at most this wide.
_SLOT_FLOOR, _BAR_CEIL = 5, 10


def keys_line(line: str, *, say: Say, style: Style) -> Text:
    """ "key words · key words", each key bold."""
    text = Text()
    for at, part in enumerate(line.split(say("hint_separator"))):
        key, _, words = part.strip().partition(" ")
        if at:
            text.append("  " + say("hint_separator").strip() + "  ", style("muted"))
        text.append(key, f"bold {style('foreground')}")
        text.append(" " + words, style("muted"))
    return text


def _total(values: Sequence[Decimal | None]) -> Decimal | None:
    """The sum, or ``None`` when any part of it was not measured."""
    known = [v for v in values if v is not None]
    if not values or len(known) != len(values):
        return None
    return sum(known, Decimal(0))


def _number_first(
    text: Text, words: str, number: str, *, strong: str, muted: str
) -> None:
    """``words`` muted, the ``number`` in them standing out."""
    start = len(text) + words.index(number)
    text.append(words, muted)
    text.stylize(strong, start, start + len(number))


def week_figures(
    days: Sequence[ModelTuiDay], *, say: Say, style: Style, compact: bool
) -> Text:
    """The week's saving, tasks, spend and best day."""
    muted, strong = style("muted"), f"bold {style('foreground')}"
    if not days:
        return Text(say("config_not_measured"), muted)
    unmeasured = say("config_not_measured")
    saved = _total([d.saved_usd for d in days])
    spent = _total([d.spent_usd for d in days])
    text = Text()
    if saved is None:
        text.append(say("dash_saved", amount=unmeasured), muted)
    else:
        text.append(say("dash_saved", amount=f"${saved:.2f}"), strong)
    text.append("\n" + say("dash_this_week") + "\n\n", muted)
    count = sum(d.tasks for d in days)
    words = say("dash_tasks_short" if compact else "dash_tasks", count=count)
    _number_first(text, words, str(count), strong=strong, muted=muted)
    amount = unmeasured if spent is None else f"${spent:.2f}"
    text.append("\n")
    _number_first(
        text,
        say("dash_spent", amount=amount),
        amount,
        strong=muted if spent is None else strong,
        muted=muted,
    )
    if compact:
        return text
    if saved:
        best = max(days, key=lambda d: d.saved_usd or Decimal(0))
        text.append("\n\n" + say("dash_best") + "\n", muted)
        text.append(
            say("dash_best_day", day=f"{best.day:%a}", amount=f"${best.saved_usd:.2f}"),
            strong,
        )
    text.append("\n\n" + say("dash_modelled"), muted)
    return text


def _value(value: Decimal) -> str:
    """ ".92" under a dollar, "1.20" from a dollar up."""
    shown = f"{value:.2f}"
    return shown[1:] if shown.startswith("0.") else shown


def _centre(words: str, slot: int) -> str:
    left = max(slot - cell_len(words), 0) // 2
    return (" " * left + words).ljust(slot)[:slot]


def bar_chart(
    days: Sequence[ModelTuiDay], *, say: Say, style: Style, width: int, height: int
) -> Text:
    """One column a day: its saving above it, the day under it. Nothing is
    drawn unless every day was measured."""
    values = [d.saved_usd for d in days if d.saved_usd is not None]
    slot = width // len(days) if days else 0
    if len(values) != len(days) or slot < _SLOT_FLOOR or height < 3:
        return Text("")
    bar = max(3, min(_BAR_CEIL, slot * 2 // 3))
    plot = height - 2
    top = max(values)
    rows = [
        max(1, round(plot * float(v / top))) if v > 0 and top > 0 else 0 for v in values
    ]
    block = say("chart_block") * bar
    text = Text(no_wrap=True)
    # Row ``level`` counts up from the axis; one row above the plot holds the
    # value of the tallest bar.
    for level in range(plot + 1, 0, -1):
        for value, high in zip(values, rows, strict=True):
            if level <= high:
                text.append(_centre(block, slot), style("secondary"))
            elif level == high + 1:
                text.append(_centre(_value(value), slot), f"bold {style('foreground')}")
            else:
                text.append(" " * slot)
        text.append("\n")
    for day in days:
        text.append(_centre(f"{day.day:%a}", slot), style("muted"))
    return text
