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
from rich.table import Table
from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiDay,
    ModelTuiModelUse,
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


def model_figures(
    days: Sequence[ModelTuiDay], *, say: Say, style: Style
) -> Table | Text:
    """Group the daily breakdown by model, preserving unknown amounts."""
    measured: dict[str, list[ModelTuiModelUse]] = {}
    for day in days:
        if day.tasks != sum(row.tasks for row in day.by_model):
            return Text(say("dash_no_breakdown"), style("warning"))
        for row in day.by_model:
            if not row.model:
                return Text(say("dash_no_breakdown"), style("warning"))
            measured.setdefault(row.model, []).append(row)
    if not measured:
        return Text(say("dash_quiet_week"), style("muted"))
    table = Table.grid(padding=(0, 2))
    for _ in range(4):
        table.add_column(overflow="fold")
    for model, rows in measured.items():
        count = sum(row.tasks for row in rows)
        tasks = Text(
            say(
                "dash_tasks_short_one" if count == 1 else "dash_tasks_short",
                count=count,
            )
        )
        if any(row.partially_measured for row in rows):
            counts = [
                row.measured_tasks for row in rows if row.measured_tasks is not None
            ]
            coverage = (
                say("dash_coverage", measured=sum(counts), count=count)
                if len(counts) == len(rows)
                else say("dash_partial_costs")
            )
            tasks.append("\n" + coverage, style("warning"))
        table.add_row(
            Text(model),
            tasks,
            say("dash_spent", amount=_amount([row.spent_usd for row in rows], say)),
            say("dash_saved", amount=_amount([row.saved_usd for row in rows], say)),
        )
    return table


def _value(value: Decimal) -> str:
    """ ".92" under a dollar, "1.20" from a dollar up."""
    shown = f"{value:.2f}"
    return shown[1:] if shown.startswith("0.") else shown


def _centre(words: str, slot: int) -> str:
    left = max(slot - cell_len(words), 0) // 2
    return (" " * left + words).ljust(slot)


def bar_chart(
    days: Sequence[ModelTuiDay], *, say: Say, style: Style, width: int, height: int
) -> Text:
    """One column a day: its saving above it, the day under it. Nothing is
    drawn unless every day was measured."""
    values = [d.saved_usd for d in days if d.saved_usd is not None]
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
            elif level == high + 1:
                text.append(_centre(_value(value), slot), f"bold {style('foreground')}")
            else:
                text.append(" " * slot)
        text.append("\n")
    for day in days:
        text.append(_centre(f"{day.day:%a}", slot), style("muted"))
    return text
