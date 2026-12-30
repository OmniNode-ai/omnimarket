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

from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.geometry import Region
from textual.strip import Strip
from textual.widgets import Button, Static

from omnimarket.nodes.node_onex_setup_effect.cli_theme import (
    style,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

#: The box of a tab.
_TOP_LEFT, _TOP_RIGHT, _LOW_LEFT, _LOW_RIGHT, _ACROSS, _DOWN = tuple(
    tui_design().drawing.box_round
)


def sections() -> tuple[str, ...]:
    """The tabs, in order, from tui_design.yaml, the only list of them (OMN-26689
    AC1). Settings has no tab: /settings, the palette and ? name it (amendment 7)."""
    return tuple(spec.id for spec in tui_design().tabs)


#: Below this width a page is narrow.
FULL_WIDTH = 100
#: Columns the tab row leaves the account before the tabs give up their
#: second space inside (operator design 2026-12-06).
ACCOUNT_ROOM = 14


def set_button_words(button: Button, words: str) -> None:
    """Change the words of a button that is as wide as its words.

    Textual's ``Button.label`` asks for a repaint only, not for a new layout. The button
    then keeps the width of the words before, and longer words are cut off (OMN-19684).
    """
    button.label = words
    button.refresh(layout=True)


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


def tab_icon(name: str) -> str:
    """A tab's icon in the form the icon mode picks (operator design 2026-12-06)."""
    icons = tui_design().icons
    spec = icons.glyphs.get(f"nav_{name}")
    return spec.shown(icons.mode) if spec is not None else ""


#: Cells of a tab's icon field. Fonts draw some icons (the ambiguous-width and
#: Nerd Font ones) one cell wide and some two; the field is two cells either way,
#: and one space follows it, so a glyph drawn wide still leaves a visible space
#: before the name (operator screenshot 2026-12-06, W7).
ICON_FIELD = 2


def tab_label(name: str) -> str:
    """A tab's icon, in a field of two cells, one space, then its name."""
    mark = tab_icon(name)
    word = say(f"nav_{name}")
    if not mark:
        return word
    return f"{mark}{' ' * max(ICON_FIELD - cell_len(mark), 0)} {word}"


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
        for name in sections():
            open_one = " -open" if name == self._current else ""
            yield Static(id=f"tab-{name}", classes=f"dp-tab{open_one}")
        yield Static(id="tab-who")

    def on_click(self, event: events.Click) -> None:
        clicked = event.widget.id if event.widget else None
        name = (clicked or "").removeprefix("tab-")
        if name in sections():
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
        # Two spaces inside each tab where the row has room, else one: the
        # padding goes before an icon does (operator design 2026-12-06).
        roomy = sum(cell_len(tab_label(name)) + 6 for name in sections())
        roomy += self.GAP * (len(sections()) + 1)
        # Down to none: the padding gives way before the icon field does, so
        # the account keeps its dot at 80 columns (W7).
        snug = roomy - 2 * len(sections())  # one space inside each side
        width = self.app.size.width
        if roomy + ACCOUNT_ROOM <= width:
            pad = "  "
        elif snug + 2 <= width:
            pad = " "
        else:
            pad = ""
        for at, name in enumerate(sections()):
            label = tab_label(name)
            here = name == self._current
            edge = style("primary" if here else "border")
            inside = " " * (cell_len(label) + 2 * len(pad))
            # The open tab is its accent border and bold accent name, with no
            # fill behind it in any theme (operator review 2026-12-06, E7).
            fill = ""
            lead = " " * self.GAP if at == 0 else ""
            top, middle, under = (Text(lead, no_wrap=True) for _ in range(3))
            top.append(_TOP_LEFT + _ACROSS * len(inside) + _TOP_RIGHT, style=edge)
            middle.append(_DOWN, style=edge)
            middle.append(pad, style=fill.strip())
            middle.append(
                label,
                style=(
                    (style("primary", "bold") + fill)
                    if here
                    else style("muted", "bold")
                ),
            )
            middle.append(pad, style=fill.strip())
            middle.append(_DOWN, style=edge)
            under.append(_LOW_LEFT + _ACROSS * len(inside) + _LOW_RIGHT, style=edge)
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


#: The setup in a few words: the dot's colour, then (words, colour) parts,
#: the most important first.
Summary = Callable[[], tuple[str, list[tuple[str, str]]]]


class PageHead(Static):
    """The page's title and what it is for; at its right, the setup in a few
    words (2026-12-05). A part that does not fit is left out whole, from the
    least important."""

    DEFAULT_CSS = """
    /* Docked rows share the top edge: the padding is where the three lines
       of tabs are drawn, with one blank line under them (amendment 10). */
    PageHead { dock: top; height: 5; padding: 4 1 0 1; text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def __init__(self, title: str, about: str, summary: Summary | None = None) -> None:
        super().__init__(id="page-title")
        self._title = title
        self._about = about
        self._summary = summary

    def on_mount(self) -> None:
        self.show()

    def on_resize(self) -> None:
        self.show()

    def _right(self, tone: str, parts: list[tuple[str, str]]) -> Text:
        """The dot and ``parts``, as drawn at the right of the title row."""
        right = Text(no_wrap=True)
        right.append(say("strip_dot") + " ", style=style(tone))
        for at, (words, role) in enumerate(parts):
            if at:
                right.append(say("hint_separator"), style=style("muted"))
            right.append(words, style=style(role))
        return right

    def show(self) -> None:
        title = Text(no_wrap=True, overflow="ellipsis")
        title.append(self._title, style=style("foreground", "bold"))
        about = "  " + self._about if self._about else ""
        room = self.content_size.width
        right: Text | None = None
        if self._summary is not None and room > 0:
            tone, parts = self._summary()
            # A part drawn in the dot's own warning or error colour is what the
            # dot means: it is never left out while the dot is shown (AC116).
            explains = {
                at
                for at, (_, role) in enumerate(parts)
                if tone != "success" and role == tone
            }
            shown = list(range(len(parts)))
            # The page's own words go first; then the counts that are fine,
            # the least important first.
            tries = [(True, list(shown)), (False, list(shown))]
            while True:
                loose = [at for at in shown if at not in explains]
                if not loose:
                    break
                shown = [at for at in shown if at != loose[-1]]
                tries.append((False, list(shown)))
            if not explains:
                tries.append((False, []))
            for with_about, kept in tries:
                if not kept:
                    break  # nothing explains the dot: no dot either
                candidate = self._right(tone, [parts[at] for at in kept])
                text_cells = title.cell_len + (len(about) if with_about else 0)
                if text_cells + 2 + candidate.cell_len <= room:
                    right = candidate
                    if with_about:
                        title.append(about, style=style("muted"))
                    break
            else:
                right = None
            if right is None and explains:
                # Not even the words that explain the dot fit beside the whole
                # title: the title is cut, those words are not.
                right = self._right(tone, [parts[at] for at in sorted(explains)])
                title.truncate(max(room - right.cell_len - 2, 1), overflow="ellipsis")
            if right is not None:
                title.append(" " * max(room - title.cell_len - right.cell_len, 1))
                title.append_text(right)
            else:  # no strip to make room for: the page's own words stay
                title.append(about, style=style("muted"))
        else:
            title.append(about, style=style("muted"))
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
    /* A panel without the keyboard keeps its title quiet (2026-12-05). */
    Panel { height: 1fr; border: round $border; border-title-color: $muted; border-title-style: none; padding: 0; background: $background; }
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


#: The Settings rows that show a label and its value (f35, items 3 and 5).
_SETTING_KEYS = (
    "settings_dashboard",
    "settings_environment",
    "settings_theme",
    "settings_notifications",
    "settings_motion",
)


def setting_column() -> int:
    """Where every Settings value starts, in every panel: past the longest label."""
    words = tui_design().words
    return max(cell_len(words[key].split()[0]) for key in _SETTING_KEYS) + 2


class SettingRow(Horizontal):
    """One Settings row: its label in the shared label column and its value
    beside it, which wraps inside its own column instead of being cut."""

    DEFAULT_CSS = """
    SettingRow { height: auto; }
    SettingRow > .slabel { height: auto; }
    SettingRow > .svalue { width: 1fr; height: auto; }
    """

    def __init__(self, *, id: str | None = None, classes: str | None = None) -> None:
        super().__init__(id=id, classes=classes)
        self._said = ""

    def compose(self) -> ComposeResult:
        label = Static("", classes="slabel")
        label.styles.width = setting_column()
        yield label
        yield Static("", classes="svalue")

    def on_mount(self) -> None:
        self.update(self._said)

    def update(self, said: str) -> None:
        """Show ``said``, a label and its value as the design writes them."""
        self._said = str(said)
        label, _, value = self._said.strip().partition(" ")
        if not self.is_mounted or not self.query(".slabel"):
            return
        self.query_one(".slabel", Static).update(label)
        self.query_one(".svalue", Static).update(value.strip())

    def render_text(self) -> str:
        """The row as the person reads it."""
        return self._said
