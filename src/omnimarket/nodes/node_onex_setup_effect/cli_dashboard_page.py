# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The words and chart of the Dashboard page (OMN-26620 AC26, D+ page 05).

Every word and glyph comes from tui_design.yaml through ``say``; a figure that
was not measured is said so and never drawn as zero.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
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


def _amount(values: Sequence[Decimal | None], say: Say) -> str:
    total = _total(values)
    return say("config_not_measured") if total is None else f"${total:.2f}"


def week_figures(
    days: Sequence[ModelTuiDay], *, say: Say, style: Style, compact: bool
) -> Text:
    """The four figures summarize the same days plotted in the chart."""
    if not days:
        return Text(say("config_not_measured"), style("muted"))
    muted, strong = style("muted"), f"bold {style('foreground')}"
    text = Text()
    count = sum(day.tasks for day in days)
    saved = _amount([day.saved_usd for day in days], say)
    spent = _amount([day.spent_usd for day in days], say)
    separator = "\n" if compact else say("hint_separator")
    for words, number in (
        (say("dash_saved", amount=saved), saved),
        (say("dash_tasks_short", count=count), str(count)),
        (say("dash_spent", amount=spent), spent),
    ):
        if text:
            text.append(separator, muted)
        _number_first(text, words, number, strong=strong, muted=muted)
    if count and all(day.saved_usd is not None for day in days):
        best = max(days, key=lambda day: day.saved_usd or Decimal(0))
        text.append(
            separator
            + say(
                "dash_best_summary",
                day=f"{best.day:%a}",
                amount=f"${best.saved_usd:.2f}",
            ),
            muted,
        )
    return text


def compact_tokens(count: int) -> str:
    """A token count as the metering table writes it: 950, 10.8k, 1.2M."""
    # Rounded the way it is shown: 999,950 is "1.0M", never "1000.0k".
    if round(count / 1_000, 1) >= 1_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def big_number(value: str, font: Mapping[str, Sequence[str]]) -> list[str]:
    """``value`` in the design's large characters, a cell between each; no rows
    when a character has no large form."""
    if not value or not font or any(char not in font for char in value):
        return []
    height = len(next(iter(font.values())))
    return [" ".join(font[char][row] for char in value) for row in range(height)]


def week_tiles(
    days: Sequence[ModelTuiDay], *, say: Say
) -> list[tuple[str, str, str, str, str]]:
    """The week as three tiles: (name, title, figure, colour, line under it)."""
    saved = _amount([day.saved_usd for day in days], say)
    spent = _amount([day.spent_usd for day in days], say)
    counts = [day.tokens for day in days]
    measured = bool(counts) and None not in counts  # as Saved and Spent (F6)
    tokens = (
        compact_tokens(sum(c or 0 for c in counts))
        if measured
        else say("config_not_measured")
    )
    return [
        (
            "tasks",
            say("tile_tasks"),
            f"{sum(d.tasks for d in days):,}",
            "foreground",
            "",
        ),
        (
            "tokens",
            say("tile_tokens"),
            tokens,
            "info" if measured else "muted",
            "",
        ),
        (
            "saved",
            say("tile_saved"),
            saved,
            "success" if saved[:1] == "$" else "muted",
            say("tile_spent", amount=spent),
        ),
    ]


def unmeasured_words(days: Sequence[ModelTuiDay], *, say: Say) -> str:
    """Why some costs of these days are unmeasured, from what each day records."""
    reasons = [
        say(f"dash_why_{name}_one" if count == 1 else f"dash_why_{name}", count=count)
        for name in ("unknown_spend", "unknown_tokens", "untotalled")
        if (count := sum(getattr(day, name) for day in days))
    ]
    if not reasons:
        return say("dash_incomplete")
    return say("dash_incomplete_why", reasons="; ".join(reasons))


def _money(value: Decimal) -> str:
    """ "$0.92": the whole amount with its currency sign, never ".92"."""
    return f"${value:.2f}"


def _centre(words: str, slot: int) -> str:
    left = max(slot - cell_len(words), 0) // 2
    return (" " * left + words).ljust(slot)


def bar_chart(
    days: Sequence[ModelTuiDay],
    *,
    say: Say,
    style: Style,
    width: int,
    height: int,
    tasks: bool = False,
) -> Text:
    """One column a day: its saving above it, the day under it. Nothing is
    drawn unless every day was measured. ``tasks`` charts each day's task count
    instead, which is always measured."""
    values = (
        [Decimal(d.tasks) for d in days]
        if tasks
        else [d.saved_usd for d in days if d.saved_usd is not None]
    )

    def _value(value: Decimal) -> str:
        return f"{int(value):,}" if tasks else _money(value)

    slot = width // len(days) if days else 0
    if len(values) != len(days) or slot < _SLOT_FLOOR or height < 3:
        return Text("")
    labels = [_value(value) for value in values]
    label_width = max(map(len, labels))
    top = max(values)
    if label_width >= slot:
        # Put each day on its own row so a wide dollar amount keeps its cents.
        bar_width = max(0, width - label_width - 5)
        text = Text()
        for day, label, value in zip(days, labels, values, strict=True):
            if text:
                text.append("\n")
            text.append(f"{day.day:%a} ", style("muted"))
            text.append(label.rjust(label_width), f"bold {style('foreground')}")
            if value > 0 and bar_width:
                length = max(1, round(bar_width * value / top))
                text.append(" " + say("chart_block") * length, style("secondary"))
        return text
    bar = max(3, min(_BAR_CEIL, slot * 2 // 3))
    plot = height - 2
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
            elif high == 0 and level == 1:
                text.append(_centre("\u2581" * bar, slot), style("border"))
            elif high == 0 and level == 2:
                text.append(_centre(_value(value), slot), style("muted"))
            elif level == high + 1:
                text.append(_centre(_value(value), slot), f"bold {style('foreground')}")
            else:
                text.append(" " * slot)
        text.append("\n")
    for day in days:
        text.append(_centre(f"{day.day:%a}", slot), style("muted"))
    return text
