# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The D+ shell of every page but the welcome (OMN-26620 AC22, AC30).

A sidebar naming the six sections with one live state word each, and a one-line
page title with the delegation state at its right. The sections, icons and words
come from tui_design.yaml; the states are what the app last read, and a state
nobody has read shows no word.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from omnimarket.nodes.node_onex_setup_effect.cli_theme import style
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

#: The sidebar's sections, in order.
SECTIONS = ("config", "model", "delegation", "dashboard", "docker", "settings")
#: Below this width the sidebar holds icons and state dots only.
FULL_WIDTH = 100


@dataclass(frozen=True)
class SectionState:
    """One section's state word; ``attention`` colours it."""

    word: str = ""
    attention: bool = False


def say(name: str, **parts: object) -> str:
    return tui_design().words[name].format(**parts)


class Sidebar(Vertical):
    """The sections down the left edge, the open one marked."""

    DEFAULT_CSS = """
    Sidebar { dock: left; width: 20; height: 100%; padding: 1 0 0 0; background: $surface; border-right: solid $border; }
    Sidebar.-narrow { width: 6; }
    Sidebar .dp-mark { height: auto; padding: 0 1; color: $primary; text-style: bold; }
    Sidebar .dp-nav { height: 2; padding: 0 1; margin-top: 1; color: $muted; text-wrap: nowrap; text-overflow: ellipsis; }
    Sidebar .dp-nav.-open { color: $foreground; background: $select-tint; text-style: bold; }
    Sidebar.-narrow .dp-nav { height: 1; }
    Sidebar.-short .dp-nav { margin-top: 0; }
    Sidebar .dp-gap { height: 1fr; }
    Sidebar #nav-who { height: 1; padding: 0 1; color: $muted; text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def __init__(
        self,
        current: str,
        states: Callable[[], Mapping[str, SectionState]],
        glyph: Callable[[str], str],
        who: Callable[[], str],
        open_section: Callable[[str], None],
    ) -> None:
        super().__init__(id="sidebar")
        self._current = current
        self._states = states
        self._glyph = glyph
        self._who = who
        self._open = open_section

    def compose(self) -> ComposeResult:
        yield Static(classes="dp-mark", id="nav-mark")
        for name in SECTIONS:
            open_one = " -open" if name == self._current else ""
            yield Static(id=f"nav-{name}", classes=f"dp-nav{open_one}")
        yield Static(classes="dp-gap")
        yield Static(id="nav-who")

    def on_click(self, event: events.Click) -> None:
        clicked = event.widget.id if event.widget else None
        name = (clicked or "").removeprefix("nav-")
        if name in SECTIONS:
            event.stop()
            self._open(name)

    def on_mount(self) -> None:
        self.fit()

    def on_resize(self) -> None:
        self.fit()

    def fit(self) -> None:
        """Icons and dots in a narrow window; one row less each in a short one."""
        width, height = self.app.size
        self.screen.set_class(width < FULL_WIDTH, "-narrow-window")
        self.set_class(width < FULL_WIDTH, "-narrow")
        self.set_class(height < 28, "-short")
        self.show()

    def show(self) -> None:
        """Draw every section from what was last read."""
        if not self.query("#nav-who"):
            return
        narrow = self.app.size.width < FULL_WIDTH
        states = self._states()
        self.query_one("#nav-mark", Static).update(
            Text(say("nav_mark_narrow" if narrow else "nav_mark"))
        )
        for name in SECTIONS:
            state = states.get(name, SectionState())
            tone = "warning" if state.attention else "muted"
            line = Text(no_wrap=True, overflow="ellipsis")
            line.append(self._glyph(name))
            if narrow:
                if state.word:
                    line.append(" " + say("nav_dot"), style=style(tone))
            else:
                line.append(" " + say(f"nav_{name}"))
                line.append("\n  " + state.word, style=style(tone))
            self.query_one(f"#nav-{name}", Static).update(line)
        self.query_one("#nav-who", Static).update(Text("" if narrow else self._who()))


class PageHead(Horizontal):
    """The page's title, with the delegation state at its right."""

    DEFAULT_CSS = """
    PageHead { dock: top; height: 1; padding: 0 2; }
    PageHead #page-title { width: 1fr; text-style: bold; color: $foreground; text-wrap: nowrap; text-overflow: ellipsis; }
    PageHead #page-state { width: auto; color: $muted; }
    """

    def __init__(self, title: str, state: Callable[[], str]) -> None:
        super().__init__(id="page-head")
        self._title = title
        self._state = state

    def compose(self) -> ComposeResult:
        yield Static(Text(self._title), id="page-title")
        yield Static(id="page-state")

    def on_mount(self) -> None:
        self.show()

    def show(self) -> None:
        if self.query("#page-state"):
            self.query_one("#page-state", Static).update(Text(self._state()))
