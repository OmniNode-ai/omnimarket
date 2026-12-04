# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The words of the Model page's Details panel (OMN-26620 AC26, D+ page 03).

Every word and glyph comes from tui_design.yaml through ``say``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from rich.cells import cell_len
from rich.text import Text

Say = Callable[..., str]
Style = Callable[[str], str]

#: The cells a fact's label takes, its value after them.
_LABEL = 11
#: The narrowest box of the fallback order.
_BOX = 16
#: The Delegation page draws its path wider (D+ page 04).
_WHERE_BOX = 26


@dataclass(frozen=True)
class ShownModel:
    """What the Details panel says about one model."""

    name: str
    provider: str
    server: str | None
    status: str
    reason: str | None
    #: "answered in 1.2 s", or "" when the test's time was not measured.
    answered: str
    last_test: str | None
    context: str | None
    price: str


def sparkline(values: Sequence[Decimal], levels: str) -> str:
    """One character of ``levels`` per value, scaled to the largest."""
    top = max(values, default=Decimal(0))
    if top <= 0:
        return levels[0] * len(values)
    last = len(levels) - 1
    return "".join(levels[round(value / top * last)] for value in values)


class Lines:
    """Lines of (words, style role) parts, built into one Text."""

    def __init__(self, style: Style) -> None:
        self.text = Text()
        self._style = style

    def line(self, *parts: tuple[str, str]) -> None:
        for words, role in parts:
            style = (
                f"bold {self._style('foreground')}"
                if role == "strong"
                else self._style(role)
            )
            self.text.append(words, style=style)
        self.text.append("\n")


def box(
    panel: Lines,
    words: str,
    width: int,
    say: Say,
    edges: str,
    *,
    strong: bool = False,
) -> None:
    """``words`` centred in a box drawn with the six characters of ``edges``."""
    top_left, top_right, bottom_left, bottom_right, flat, side = list(say(edges))
    left = (width - cell_len(words)) // 2
    right = width - cell_len(words) - left
    indent = "  "
    panel.line((indent + top_left + flat * width + top_right, "muted"))
    panel.line(
        (indent + side, "muted"),
        (" " * left + words + " " * right, "strong" if strong else "foreground"),
        (side, "muted"),
    )
    panel.line((indent + bottom_left + flat * width + bottom_right, "muted"))


def _chain(panel: Lines, chain: Sequence[str], say: Say, *, compact: bool) -> None:
    arrow = f" {say('model_arrow')} "
    if not chain:
        panel.line((say("model_auto_order"), "muted"))
    elif compact:
        parts = [
            (say("model_your_task") + arrow, "muted"),
            (chain[0], "foreground"),
        ]
        if len(chain) > 1:
            parts.append((arrow + say("model_if_fails") + arrow, "muted"))
            parts.append((chain[1], "foreground"))
        panel.line(*parts)
    else:
        task = say("model_your_task")
        shown = (task, *chain[:2])
        width = max(_BOX, max(cell_len(words) for words in shown) + 4)
        under = " " * (3 + width // 2)
        panel.line((say("model_fallback_order"), "muted"))
        box(panel, task, width, say, "model_box")
        panel.line((under + say("model_down"), "muted"))
        box(panel, chain[0], width, say, "model_box_first")
        if len(chain) > 1:
            panel.line(
                (under + say("model_pipe") + " " + say("model_if_fails"), "muted")
            )
            panel.line((under + say("model_down"), "muted"))
            box(panel, chain[1], width, say, "model_box")


def details(
    model: ShownModel,
    *,
    chain: Sequence[str],
    saved: Sequence[Decimal] | None,
    say: Say,
    style: Style,
    compact: bool = False,
) -> Text:
    """The Details panel; ``compact`` is the short form under the list."""
    panel = Lines(style)

    def gap() -> None:
        panel.line()

    if not compact:
        panel.line((model.name, "foreground"))
        panel.text.stylize("bold")
        server = f"  {model.server}" if model.server else ""
        panel.line((model.provider + server, "muted"))
        gap()
    dot, words, role = _status(model, say)
    panel.line((dot + " ", role), (words, "foreground"))
    if model.reason:
        panel.line(("  " + model.reason, "muted"))
    gap()

    def fact(name: str, value: str) -> tuple[tuple[str, str], tuple[str, str]]:
        return (say(name).ljust(_LABEL), "muted"), (value, "foreground")

    unknown = say("config_not_measured")
    last = fact("model_last_test", model.last_test or unknown)
    context = fact("model_context", model.context or unknown)
    if compact:
        panel.line(*last, ("   ", "muted"), *context)
    else:
        panel.line(*last)
        panel.line(*context)
    panel.line(*fact("model_price", model.price))
    gap()
    _chain(panel, chain, say, compact=compact)
    gap()
    heading = (say("model_seven_days_short").ljust(_LABEL), "muted")
    if saved is None:
        if compact:
            panel.line(heading, (unknown, "muted"))
        else:
            panel.line((say("model_seven_days"), "muted"))
            panel.line((unknown, "muted"))
    else:
        amount = say("model_saved", amount=f"${sum(saved, Decimal(0)):.2f}")
        graph = (
            (sparkline(saved, say("spark_levels")), "secondary"),
            ("  " + amount, "foreground"),
        )
        if compact:
            panel.line(heading, *graph)
        else:
            panel.line((say("model_seven_days"), "muted"))
            panel.line(*graph)
    panel.text.rstrip()
    return panel.text


def _status(model: ShownModel, say: Say) -> tuple[str, str, str]:
    """The dot, the sentence and the dot's colour."""
    if model.status == "ready":
        words = (
            say("model_status_answered", answered=model.answered)
            if model.answered
            else say("model_status_ready")
        )
        return say("model_dot"), words, "success"
    if model.status == "failed":
        return say("model_dot"), say("model_not_working"), "error"
    if model.status == "untested":
        return say("config_hollow"), say("model_not_tested"), "warning"
    if model.status == "unavailable":
        return say("model_dot"), say("model_status_unavailable"), "error"
    return say("config_hollow"), say("model_status_listed"), "muted"


def where_a_task_goes(*, chain: Sequence[str], say: Say, style: Style) -> Text:
    """The Delegation page's right panel (D+ page 04): the path a task takes."""
    panel = Lines(style)
    names = [say("deleg_claude_code"), say("deleg_onex"), *chain[:2]]
    width = max(_WHERE_BOX, max(cell_len(name) for name in names) + 4)
    under = " " * (3 + width // 2)
    down = (under + say("model_down"), "muted")
    box(panel, names[0], width, say, "model_box")
    panel.line(down)
    box(panel, names[1], width, say, "model_box_first", strong=True)
    if chain:
        panel.line(down)
        box(panel, chain[0], width, say, "model_box")
    else:
        panel.line(down)
        panel.line(("  " + say("model_auto_order"), "muted"))
    if len(chain) > 1:
        panel.line((under + say("model_pipe") + " " + say("model_if_fails"), "muted"))
        panel.line(down)
        box(panel, chain[1], width, say, "model_box")
    panel.line()
    panel.line((say("deleg_last_resort"), "muted"))
    panel.text.rstrip()
    return panel.text


def week_so_far(
    *,
    tasks: int | None,
    saved: Sequence[Decimal] | None,
    say: Say,
    style: Style,
) -> Text:
    """What the last 7 days measured, at the foot of that panel."""
    panel = Lines(style)
    panel.line((say("model_seven_days"), "muted"))
    if tasks is None or saved is None:
        panel.line((say("config_not_measured"), "muted"))
    else:
        panel.line((say("deleg_tasks_handled", count=tasks), "foreground"))
        amount = say("model_saved", amount=f"${sum(saved, Decimal(0)):.2f}")
        panel.text.append(amount + "\n", f"bold {style('foreground')}")
        panel.line((sparkline(saved, say("spark_levels")), "secondary"))
    panel.text.rstrip()
    return panel.text
