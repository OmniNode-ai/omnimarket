# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The D+ shell of every page but the welcome (OMN-26620 AC22, AC30).

One row of tabs across the top, naming five sections with a state dot where
one needs a look and the account at its right; under it a one-line page title.
No sidebar (operator 2026-12-04). The words come from tui_design.yaml; a state
nobody has read shows no dot.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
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
    """The sections in one row across the top, the account at its right.

    The open tab is a filled block; a tab whose page needs you carries an amber
    or red dot, and a healthy one none (amendment 8). The full wording is in
    its page.
    """

    DEFAULT_CSS = """
    TabBar { dock: top; height: 1; padding: 0 1; }
    /* Spaced, not packed: three cells between one highlight and the next. */
    TabBar .dp-tab { width: auto; height: 1; margin-right: 3; color: $foreground; }
    TabBar #tab-who { width: 1fr; height: 1; text-align: right; }
    """

    def __init__(
        self,
        current: str,
        states: Callable[[], Mapping[str, SectionState]],
        account: Callable[[], tuple[str, str]],
        open_section: Callable[[str], None],
    ) -> None:
        super().__init__(id="tab-bar")
        self._current = current
        self._states = states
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

    @staticmethod
    def _dot(state: SectionState) -> tuple[str, str] | None:
        """The dot after a name and its colour, only when the page needs you:
        amber when something is not tested, red when something is not working."""
        if state.tone in ("warning", "error"):
            return say("nav_dot"), state.tone
        return None

    def show(self) -> None:
        """Draw every tab from what was last read."""
        if not self.query("#tab-who"):
            return
        states = self._states()
        used = 2 + 3 * len(SECTIONS)  # the row's edges and the gaps
        for name in SECTIONS:
            here = name == self._current
            lead = (
                f"{style('tab_open_text', 'bold')} on {style('tab_open')}"
                if here
                else style("muted")
            )
            tab = Text(" " + say(f"nav_{name}"), style=lead, no_wrap=True)
            dot = self._dot(states.get(name, SectionState()))
            if dot:
                tab.append(" ")
                tab.append(dot[0], style=style(dot[1]))
            tab.append(" ")
            if here:
                tab.stylize(f"on {style('tab_open')}")
            used += tab.cell_len
            self.query_one(f"#tab-{name}", Static).update(tab)
        words, role = self._account()
        # The account gives way before a tab name does: its dot alone is left.
        if words and used + len(words) + 1 > self.app.size.width:
            words = words.split()[0]
        self.query_one("#tab-who", Static).update(
            Text(words, style=style(role), no_wrap=True)
        )


class PageHead(Static):
    """The page's title and what it is for."""

    DEFAULT_CSS = """
    /* Docked rows share the top edge: the padding is where the tabs are drawn,
       with one blank line under them. */
    PageHead { dock: top; height: 3; padding: 2 1 0 1; text-wrap: nowrap; text-overflow: ellipsis; }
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
    """The page's one hint line: its keys, the last of them "? more"."""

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
