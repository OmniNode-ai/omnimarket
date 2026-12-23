# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The words of the Model page's Details panel (OMN-26620 AC26, D+ page 03).

Every word and glyph comes from tui_design.yaml through ``say``.
"""

from __future__ import annotations

import re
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
    #: The status as the list says it, with its dot and colour role.
    dot: str
    state: str
    role: str
    your_pick: bool
    last_test: str | None
    context: str | None
    price: str
    #: The settings file the model is written in (OMN-26620 AC189).
    kept_in: str | None = None


#: A failed test's words, and the plain reason said instead of them.
_WHY = (
    ("model_why_key", ("key refused", "refused the key", "unauthorized", "401")),
    ("model_why_credit", ("credit", "quota", "402", "billing")),
    ("model_why_busy", ("busy", "rate limit", "429", "throttl")),
    ("model_why_missing", ("not found", "404", "no such model")),
    ("model_why_silent", ("timed out", "timeout", "no answer", "connect")),
)


def why(reason: str | None) -> str:
    """The word for why a test failed; the provider's own text is never shown."""
    said = (reason or "").lower()
    for word, signs in _WHY:
        # A status code is a whole number: 401 in a port or id is not one.
        if any(
            re.search(rf"\b{sign}\b", said) if sign.isdigit() else sign in said
            for sign in signs
        ):
            return word
    return "model_why_other"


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


#: Where a long value may fold inside a run of letters: after one of these.
_FOLD_AFTER = ".:/·,"


def _chars_in(text: str, cells: int) -> int:
    """How many of ``text``'s first letters fit in ``cells`` cells."""
    used = 0
    for at, char in enumerate(text):
        used += cell_len(char)
        if used > cells:
            return at
    return len(text)


def fold(value: str, room: int) -> list[str]:
    """``value`` in lines of at most ``room`` cells (2026-12-05: an address was
    cut mid-word at the panel's edge). A line ends at a space when one falls at
    least half way along it, else after a "." ":" "/" "·" or "," that fits;
    with neither, at the room."""
    pieces: list[str] = []
    rest = value
    while cell_len(rest) > room > 0:
        fits = max(1, _chars_in(rest, room))  # in cells: wide letters (R2-9)
        head = rest[: fits + 1]  # a space just past the room still ends the line
        space = head.rfind(" ")
        mark = max(
            (at + 1 for at, char in enumerate(rest[:fits]) if char in _FOLD_AFTER),
            default=0,
        )
        cut = space if space >= fits // 2 else mark or fits
        pieces.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    pieces.append(rest)
    return pieces


def details(
    model: ShownModel,
    *,
    then: str,
    say: Say,
    style: Style,
    named: bool = False,
    width: int = 0,
) -> Text:
    """The Details panel (OMN-26620 AC73, AC75); ``then`` is the sentence on
    what is tried after the first, "" while delegation's order is not read."""
    panel = Lines(style)
    if named:  # too long for the border: said here, folded, never cut
        panel.line((model.name, "strong"))
        panel.line()
    state = model.state
    if model.status in ("failed", "unavailable") and state != say("model_row_refused"):
        reason = (
            "model_why_no_key" if model.status == "unavailable" else why(model.reason)
        )
        state = say("model_not_working_why", reason=say(reason))
    pick = f" · {say('model_your_pick')}" if model.your_pick else ""
    panel.line((model.dot + " ", model.role), (state + pick, "foreground"))
    if model.status in ("failed", "unavailable"):
        panel.line((say("model_press_test"), "warning"))
    panel.line()

    def fact(name: str, value: str) -> None:
        room = width - _LABEL if width > _LABEL + 8 else 0
        first, *more = fold(value, room) if room else [value]
        panel.line((say(name).ljust(_LABEL), "muted"), (first, "foreground"))
        for piece in more:  # under the value, not under the label
            panel.line((" " * _LABEL, "muted"), (piece, "foreground"))

    fact("model_last_test", model.last_test or say("model_never_tested"))
    fact("model_provider", model.provider)
    if model.server:
        fact("model_address", model.server)
    if model.kept_in:
        fact("model_kept_in", model.kept_in)
    fact("model_context", model.context or say("config_not_measured"))
    fact("model_price", model.price)
    if then:
        panel.line()
        panel.line((then, "muted"))
    panel.text.rstrip()
    return panel.text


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
