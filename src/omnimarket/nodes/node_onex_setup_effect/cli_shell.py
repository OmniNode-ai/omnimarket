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

#: The sidebar's sections, in order.
SECTIONS = ("config", "model", "delegation", "dashboard", "docker", "settings")
#: Below this width the sidebar holds icons and state dots only.
FULL_WIDTH = 100


@dataclass(frozen=True)
class SectionState:
    """One section's state word; ``tone`` is "", "warning" or "error"."""

    word: str = ""
    tone: str = ""


#: Rules that depend on the screen's class. A widget's own DEFAULT_CSS is
#: scoped to it, so these live in the app's stylesheet.
NARROW_CSS = """
.-narrow-window PageHead, .-narrow-window HintLine { padding: 0 1 0 8; }
"""


def say(name: str, **parts: object) -> str:
    """A sentence from the words table; a count of one takes ``<name>_one``."""
    words = tui_design().words
    if parts.get("count") == 1:
        name = f"{name}_one" if f"{name}_one" in words else name
    return words[name].format(**parts)


class Sidebar(Vertical):
    """The sections down the left edge, the open one marked."""

    DEFAULT_CSS = """
    Sidebar { dock: left; width: 20; height: 100%; padding: 1 0 0 0; background: $surface; }
    Sidebar.-narrow { width: 6; padding: 0; }
    Sidebar .dp-mark { height: auto; margin-bottom: 2; padding: 0 2; color: $primary; text-style: bold; }
    Sidebar.-narrow .dp-mark { padding: 0 1; }
    Sidebar .dp-nav { height: 2; padding: 0; width: 100%; margin-top: 1; color: $muted; text-wrap: nowrap; text-overflow: ellipsis; }
    Sidebar .dp-nav.-open { color: $foreground; }
    Sidebar.-narrow .dp-nav { height: 1; }
    Sidebar.-short .dp-nav { margin-top: 0; }
    /* The narrow rail has the rows to spare: one between the icons. */
    Sidebar.-narrow .dp-nav { margin-top: 1; }
    Sidebar .dp-gap { height: 1fr; }
    Sidebar #nav-who { height: 1; margin-bottom: 1; padding: 0 2; color: $muted; text-wrap: nowrap; text-overflow: ellipsis; }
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

    def _tint(self) -> str:
        return f" on {self.app.get_css_variables()['select-tint']}"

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
        width = 6 if narrow else 20
        for name in SECTIONS:
            state = states.get(name, SectionState())
            tone = state.tone or "muted"
            here = name == self._current
            # The open section's name row alone carries the selection tint.
            # A name is drawn in the text colour; only the rail's icons stay muted.
            lead = style("foreground", "bold") if here else ""
            named = lead or style("foreground")
            row = Text()
            row.append("  " + self._glyph(name), style=lead)
            if narrow:
                if state.tone:
                    # The dot keeps its own colour on the open section too.
                    row.append(" ")
                    row.append(say("nav_dot"), style=style(tone))
            else:
                row.append(" " + say(f"nav_{name}"), style=named)
            if here:
                row.pad_right(max(width - row.cell_len, 0))
                row.stylize(self._tint().strip())
            line = Text(no_wrap=True, overflow="ellipsis")
            line.append_text(row)
            if not narrow:
                line.append("\n    " + state.word, style=style(tone))
            self.query_one(f"#nav-{name}", Static).update(line)
        self.query_one("#nav-who", Static).update(Text("" if narrow else self._who()))


class PageHead(Horizontal):
    """The page's title and what it is for, with the delegation state right."""

    DEFAULT_CSS = """
    /* The sidebar is drawn over the first columns: the padding keeps clear. */
    PageHead { dock: top; height: 1; padding: 0 1 0 22; }
    PageHead #page-title { width: 1fr; height: 1; color: $foreground; text-wrap: nowrap; text-overflow: ellipsis; }
    PageHead #page-state { width: auto; height: 1; }
    """

    def __init__(
        self, title: str, about: str, state: Callable[[], tuple[str, str]]
    ) -> None:
        super().__init__(id="page-head")
        self._title = title
        self._about = about
        self._state = state

    def compose(self) -> ComposeResult:
        yield Static(id="page-title")
        yield Static(id="page-state")

    def on_mount(self) -> None:
        self.show()

    def show(self) -> None:
        if not self.query("#page-state"):
            return
        title = Text(no_wrap=True, overflow="ellipsis")
        title.append(self._title, style=style("foreground", "bold"))
        if self._about:
            title.append("  " + self._about, style=style("muted"))
        self.query_one("#page-title", Static).update(title)
        words, role = self._state()
        self.query_one("#page-state", Static).update(
            Text(words, style=style(role), no_wrap=True)
        )


class HintLine(Static):
    """The page's one hint line: its keys, the last of them "? more"."""

    DEFAULT_CSS = """
    HintLine { dock: bottom; height: 1; padding: 0 1 0 22; text-wrap: nowrap; text-overflow: ellipsis; }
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
