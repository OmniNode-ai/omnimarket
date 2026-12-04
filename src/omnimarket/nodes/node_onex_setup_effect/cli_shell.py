# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The D+ shell of every page but the welcome (OMN-26620 AC22, AC30).

One row of tabs across the top, naming five sections with a state dot where
one needs a look and the account at its right; under it a one-line page title.
No sidebar (operator 2026-12-04). The words come from tui_design.yaml; a state
nobody has read shows no dot.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.geometry import Region
from textual.strip import Strip
from textual.widgets import Static

from omnimarket.nodes.node_onex_setup_effect.cli_theme import style
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

#: The tabs, in order. Settings has no tab: /settings, the palette and ? name it
#: (amendment 7).
SECTIONS = ("config", "model", "delegation", "dashboard", "docker")
#: Below this width a page is narrow.
FULL_WIDTH = 100


@dataclass(frozen=True)
class SectionState:
    """One section's state word; ``tone`` is "", "warning" or "error"."""

    word: str = ""
    tone: str = ""


def say(name: str, **parts: object) -> str:
    """A sentence from the words table; a count of one takes ``<name>_one``."""
    words = tui_design().words
    if parts.get("count") == 1:
        name = f"{name}_one" if f"{name}_one" in words else name
    return words[name].format(**parts)


class TabBar(Horizontal):
    """The sections across the top, the account at the right (amendments 11, 12).

    Every tab is its own rounded box. The open one is drawn in the primary
    colour on a faint fill of its own; the others are grey boxes with muted
    names. No tab carries a dot: a page's state is shown inside the page.
    """

    DEFAULT_CSS = """
    TabBar { dock: top; height: 3; }
    TabBar .dp-tab { width: auto; height: 3; }
    TabBar #tab-who { width: 1fr; height: 3; }
    """

    #: Cells between one box and the next, and before the first.
    GAP = 1

    def __init__(
        self,
        current: str,
        account: Callable[[], tuple[str, str]],
        open_section: Callable[[str], None],
    ) -> None:
        super().__init__(id="tab-bar")
        self._current = current
        self._account = account
        self._open = open_section

    def compose(self) -> ComposeResult:
        for name in SECTIONS:
            open_one = " -open" if name == self._current else ""
            yield Static(id=f"tab-{name}", classes=f"dp-tab{open_one}")
        yield Static(id="tab-who")

    def on_click(self, event: events.Click) -> None:
        clicked = event.widget.id if event.widget else None
        name = (clicked or "").removeprefix("tab-")
        if name in SECTIONS:
            event.stop()
            self._open(name)

    def on_mount(self) -> None:
        self.show()

    def on_resize(self) -> None:
        self.show()

    def show(self) -> None:
        """Draw each tab's box: its top, its name, its bottom."""
        if not self.query("#tab-who"):
            return
        used = 0
        for at, name in enumerate(SECTIONS):
            word = say(f"nav_{name}")
            here = name == self._current
            edge = style("primary" if here else "border")
            inside = " " * (len(word) + 2)
            fill = f" on {style('tab_open_fill')}" if here else ""
            lead = " " * self.GAP if at == 0 else ""
            top, middle, under = (Text(lead, no_wrap=True) for _ in range(3))
            top.append("\u256d" + "\u2500" * len(inside) + "\u256e", style=edge)
            middle.append("\u2502", style=edge)
            middle.append(" ", style=fill.strip())
            middle.append(
                word,
                style=(style("primary", "bold") + fill) if here else style("muted"),
            )
            middle.append(" ", style=fill.strip())
            middle.append("\u2502", style=edge)
            under.append("\u2570" + "\u2500" * len(inside) + "\u256f", style=edge)
            for row in (top, middle, under):
                row.append(" " * self.GAP)
            used += middle.cell_len
            self.query_one(f"#tab-{name}", Static).update(
                Text("\n", no_wrap=True).join((top, middle, under))
            )
        words, role = self._account()
        rest = max(self.app.size.width - used, 0)
        # The account gives way before a tab name does: its dot alone is left.
        # The account gives way before a tab name does, a whole word at a
        # time: the first name or "signed out", then its dot alone.
        if words and len(words) + 1 > rest:
            shorter = (
                say("page_head_signed_out_short")
                if words == say("page_head_signed_out")
                else " ".join(words.split()[:2])
            )
            words = shorter if len(shorter) + 1 <= rest else words.split()[0]
        middle = Text(" " * max(rest - len(words) - 1, 0), no_wrap=True)
        middle.append(words, style=style(role))
        middle.append(" ")
        self.query_one("#tab-who", Static).update(
            Text("\n", no_wrap=True).join((Text(""), middle, Text("")))
        )


class PageHead(Static):
    """The page's title and what it is for."""

    DEFAULT_CSS = """
    /* Docked rows share the top edge: the padding is where the three lines
       of tabs are drawn, with one blank line under them (amendment 10). */
    PageHead { dock: top; height: 5; padding: 4 1 0 1; text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def __init__(self, title: str, about: str) -> None:
        super().__init__(id="page-title")
        self._title = title
        self._about = about

    def on_mount(self) -> None:
        self.show()

    def show(self) -> None:
        title = Text(no_wrap=True, overflow="ellipsis")
        title.append(self._title, style=style("foreground", "bold"))
        if self._about:
            title.append("  " + self._about, style=style("muted"))
        self.update(title)


class HintLine(Static):
    """The page's one hint line: its keys, the last of them "? keys"."""

    DEFAULT_CSS = """
    HintLine { dock: bottom; height: 1; padding: 0 1; text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def __init__(self, line: Text) -> None:
        super().__init__(line, id="hint")


class Panel(Vertical):
    """A rounded panel, its title in the top border and a note at its right.

    Only the panel holding the keyboard is drawn in the accent (AC24).
    """

    DEFAULT_CSS = """
    Panel { height: 1fr; border: round $border; border-title-color: $foreground; border-title-style: none; padding: 0; background: $background; }
    Panel:focus-within { border: round $accent; border-title-color: $accent; border-title-style: bold; }
    """

    def __init__(self, title: str, *, id: str | None = None) -> None:
        super().__init__(id=id, classes="dp-panel")
        self.border_title = title
        self._note = ""

    @property
    def note(self) -> str:
        return self._note

    def set_note(self, note: str) -> None:
        if note != self._note:
            self._note = note
            self.refresh()

    def render_lines(self, crop: Region) -> list[Strip]:
        lines = super().render_lines(crop)
        if not self._note or crop.y != 0 or not lines:
            return lines
        words = f" {self._note} "
        width = len(words)
        at = self.outer_size.width - width - 2 - crop.x
        top = lines[0]
        if at <= 0 or at + width > top.cell_length:
            return lines
        muted = Style.parse(style("muted"))
        ground = next(iter(top.crop(at, at + 1)), None)
        if ground is not None and ground.style is not None:
            muted = Style(bgcolor=ground.style.bgcolor) + muted
        lines[0] = Strip.join(
            [
                top.crop(0, at),
                Strip([Segment(words, muted)], width),
                top.crop(at + width, top.cell_length),
            ]
        )
        return lines
