# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the main screen of the onex TUI is made of: the menu under the prompt, the answers,
the cards and the welcome.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, NamedTuple
from urllib.parse import urlparse

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, Group, RenderableType
from rich.console import RenderResult as ConsoleResult
from rich.markdown import CodeBlock, Heading, Markdown, MarkdownElement
from rich.rule import Rule
from rich.segment import Segment
from rich.style import Style
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from rich.theme import Theme as RichTheme
from textual import events
from textual.color import Color
from textual.containers import VerticalScroll
from textual.visual import VisualType
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from omnimarket.handlers.shown_values import shown_money
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import run_environment
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import cut_middle
from omnimarket.nodes.node_onex_setup_effect.cli_selection import SELECT, RowBar, prefix
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import (
    DASH,
    STATE_DONE,
    STATE_RUNNING,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import (
    active_colours,
    colours_for,
    recolour,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.cli_welcome_cards import (
    flow_diagram,
    setup_cards,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    ModelTuiFooterKey,
    ModelTuiTheme,
    tui_design,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_status import (
    ModelTuiStatus,
)
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    ModelTuiCommand,
    _file_row,
    _finite,
    _measured_cost,
    _menu_row,
    _printable,
    _say,
    _version,
    icon,
)


class _CommandMenu(RowBar, OptionList):
    """The / menu (OMN-26620 AC18, AC25): a row a command, the selected one tinted
    and alone wrapping, and under them how many more there are, never a scrollbar.
    After an ``@`` its rows are files, each by its path (AC202)."""

    def __init__(self) -> None:
        super().__init__(id="palette", classes=SELECT)
        self._entries: Sequence[ModelTuiCommand | str] = ()
        #: The line under the rows, with the menu's lower edge.
        self.more = Static(id="palette-more")

    def fill(self, entries: Sequence[ModelTuiCommand | str]) -> None:
        # Emptied first: clearing moves the highlight, which redraws by entry.
        self._entries = ()
        self.clear_options()
        self._entries = entries
        self.add_options(
            Option(
                self._row(entry, False),
                id=entry if isinstance(entry, str) else " ".join(entry.path),
            )
            for entry in entries
        )
        self.shown(bool(entries))
        if entries:
            self.highlighted = 0

    def shown(self, shown: bool) -> None:
        self.display = shown
        self.more.display = shown

    def say(self, words: str) -> None:
        """One line in place of the rows."""
        self.fill(())
        self.more.display = True
        self.more.update(Text(prefix(False) + words))

    def chosen(self) -> str:
        """The marked row's command or file, or nothing when the menu is closed."""
        if not self.display or self.highlighted is None:
            return ""
        return self.get_option_at_index(self.highlighted).id or ""

    def _row(self, entry: ModelTuiCommand | str, selected: bool) -> Text:
        width = self.size.width or self.app.size.width
        if isinstance(entry, str):
            return _file_row(entry, width=width)
        return _menu_row(
            entry, selected=selected, width=width, console=self.app.console
        )

    def watch_highlighted(self, highlighted: int | None) -> None:
        super().watch_highlighted(highlighted)
        self._draw()

    def on_resize(self) -> None:
        self._draw()

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        self._count()

    def _draw(self) -> None:
        for at, entry in enumerate(self._entries):
            self.replace_option_prompt_at_index(
                at, self._row(entry, at == self.highlighted)
            )
        self._fit()

    def _row_heights(self) -> list[int]:
        """The lines each command takes."""
        return [
            str(self.get_option_at_index(at).prompt).count("\n") + 1
            for at in range(self.option_count)
        ]

    def _fit(self) -> None:
        """When the commands do not fit, one of the rows goes to the count."""
        rows = tui_design().palette.max_rows
        overflow = sum(self._row_heights()) > rows
        self.styles.max_height = rows - (1 if overflow else 0)
        self.more.styles.height = 1
        self.call_after_refresh(self._follow)

    def _follow(self) -> None:
        self.scroll_to_highlight()
        self._count()

    def _count(self) -> None:
        if not self.display:
            return
        design = tui_design()
        rows = design.palette.max_rows
        heights = self._row_heights()
        words = ""
        if sum(heights) > rows:
            end = int(self.scroll_offset.y) + rows - 1
            below = sum(sum(heights[:at]) >= end for at in range(len(heights)))
            if below:  # of files only the first are here, so no count
                files = isinstance(self._entries[0], str)
                more = design.files.more if files else design.palette.more
                words = more.format(count=below)
        self.more.update(Text(prefix(False) + words if words else ""))


def _cloud_panel() -> Text:
    """The way to the cloud dashboard (OMN-27629 C4, OMN-26620 AC206). The panel is
    narrow: a long line is cut with an ellipsis, never wrapped."""
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append(_say("dash_cloud_none"), style=_style("muted"))
    dashboard = run_environment()[1]
    if dashboard:
        text.append("\n")
        text.append(
            _say("dash_cloud_open", host=urlparse(dashboard).netloc or dashboard),
            style=f"{_style('accent')} link {dashboard}",
        )
    return text


def _claude_missing(status: ModelTuiStatus) -> bool:
    return status.hooks.get("claude_code") == "not_installed"


def summary_renderable(status: ModelTuiStatus | None) -> Text:
    """The start screen's two-line status block; always two lines, so nothing jumps."""
    design = tui_design()
    glyphs = design.glyphs
    if status is None or (status.delegation is None and status.models is None):
        return Text(
            f"{glyphs.dot_off} {_say('status_reading')}\n", style=_style("muted")
        )
    on = status.delegation == "hook"
    unknown = status.delegation == "unknown"
    first = Text(no_wrap=True, overflow="crop")
    if _claude_missing(status):
        first.append(
            f"{glyphs.dot_off} {_say('home_claude_missing')}", style=_style("warning")
        )
    elif status.delegation is None:
        first.append(
            f"{glyphs.dot_off} {_say('delegation_reading')}", style=_style("muted")
        )
    elif unknown:
        first.append(
            f"{glyphs.dot_off} {_say('summary_unknown')}", style=_style("warning")
        )
        first.append("   " + _say("summary_unknown_note"), style=_style("muted"))
    else:
        first.append(
            f"{glyphs.dot_on if on else glyphs.dot_off} "
            f"{_say('summary_on' if on else 'summary_off')}",
            style=_style("success" if on else "muted"),
        )
        first.append(
            "   " + _say("summary_on_note" if on else "summary_off_note"),
            style=_style("muted"),
        )
    second = Text(no_wrap=True, overflow="crop")
    if status.models is None and status.problem:
        # OMN-26620 AC115: the setup could not be read: no count, the next step.
        second.append(
            f"{glyphs.warning} {_say('summary_setup_unread')}", style=_style("warning")
        )
    elif status.models:
        if status.ready_models is None:
            second.append(
                _say("home_models_saved", count=status.models), style=_style("muted")
            )
        else:
            ready = status.ready_models
            second.append(
                f"{glyphs.done if ready else glyphs.dot_off} {_say('summary_models', count=ready)}",
                style=_style("success" if ready else "warning"),
            )
        if status.model:
            second.append(
                "   " + _say("start_first", model=status.model), style=_style("muted")
            )
    else:
        second.append(
            f"{glyphs.dot_off} {_say('summary_none')}", style=_style("primary")
        )
        second.append("   " + _say("summary_none_note"), style=_style("muted"))
    return Text("\n").join([first, second])


class TaskCard:
    """A delegated task as a card (OMN-26620 AC3, AC9, AC10)."""

    _STATES = (STATE_RUNNING, STATE_DONE, "fallback", "failed")

    def __init__(self, recorded: Mapping[str, object]) -> None:
        self._recorded = dict(recorded)

    @classmethod
    def from_recorded(cls, recorded: Mapping[str, object]) -> TaskCard:
        return cls(recorded)

    @property
    def state(self) -> str:
        raw = str(self._recorded.get("state", STATE_DONE)).strip().lower()
        aliases = {
            "run": STATE_RUNNING,
            STATE_RUNNING: STATE_RUNNING,
            "ok": STATE_DONE,
            STATE_DONE: STATE_DONE,
            "success": STATE_DONE,
            "fallback": "fallback",
            "claude": "fallback",
            "failed": "failed",
            "error": "failed",
            "fail": "failed",
        }
        return aliases.get(raw, STATE_DONE)

    @property
    def model(self) -> str:
        return str(self._recorded.get("model", ""))

    _TASK_FIELDS = ("task", "task_text", "title", "prompt", "summary", "description")

    @property
    def task(self) -> str:
        for field in self._TASK_FIELDS:
            value = self._recorded.get(field)
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""

    @property
    def route(self) -> str:
        raw = str(self._recorded.get("route", "")).strip().lower()
        if raw in ("cheap", "route_cheap"):
            return "cheap"
        if raw in ("fallback", "route_fallback", "claude"):
            return "fallback"
        state = self.state
        if state == "fallback":
            return "fallback"
        if state == "failed":
            return "failed"
        return "cheap"

    def mark(self) -> str:
        glyphs = tui_design().task_card.glyphs
        # The design file names a glyph for every state; an unknown state shows
        # the done one rather than a glyph written here (AC8).
        return glyphs.get(self.state, glyphs.get(STATE_DONE, ""))

    def bar_colour_token(self) -> str:
        card = tui_design().task_card
        return card.bar_colours.get(self.state, card.state_bar_colour)

    def bar_colour(self) -> str:
        """The bar's colour in the theme on screen (AC3, AC5)."""
        token = self.bar_colour_token()
        return str(getattr(active_colours(), token, token))

    @staticmethod
    def _format_tokens(value: object) -> str:
        try:
            number = int(float(str(value)))
        except (OverflowError, TypeError, ValueError):
            return str(value)[:40]
        if abs(number) >= 1000:
            scaled = number / 1000
            if scaled == int(scaled):
                return f"{int(scaled)}k"
            return f"{scaled:.1f}k"
        return str(number)

    def _tokens(self) -> object:
        record = self._recorded
        if record.get("tokens") is not None:
            return record.get("tokens")
        if record.get("total_tokens") is not None:
            return record.get("total_tokens")
        if record.get("tokens_total") is not None:
            return record.get("tokens_total")
        in_tokens = record.get("tokens_in")
        out_tokens = record.get("tokens_out")
        if in_tokens is not None or out_tokens is not None:
            try:
                return int(str(in_tokens or 0)) + int(str(out_tokens or 0))
            except (TypeError, ValueError):
                pass
        return record.get("tokens")

    def _cost(self) -> object:
        return self._recorded.get("cost")

    @staticmethod
    def _decimals(value: object, digits: int) -> str:
        try:
            return f"{float(str(value)):.{digits}f}"
        except ValueError:
            return str(value)

    def facts_line(self) -> str:
        """The card's second line, from the design's templates (AC8). A figure
        the record does not carry reads "not recorded", never "None"."""
        card = tui_design().task_card
        if self.state == "failed":
            return card.failure_template.format(model=self.model)
        tokens, seconds, cost = (
            self._tokens(),
            self._recorded.get("seconds"),
            self._cost(),
        )
        template = (
            card.fallback_facts_template
            if self.state == "fallback"
            else card.facts_template
        )
        return template.format(
            model=self.model,
            tokens=card.not_recorded
            if tokens is None
            else card.tokens_template.format(tokens=self._format_tokens(tokens)),
            seconds=card.not_recorded
            if seconds is None
            else card.seconds_template.format(seconds=self._decimals(seconds, 1)),
            cost=card.not_recorded
            if cost is None
            else card.cost_template.format(cost=self._decimals(cost, 4)),
        )

    def render(self) -> object:
        return Group(*self.lines())

    def lines(self) -> list[Text]:
        """The card's two lines: the state bar, then the facts."""
        card = tui_design().task_card
        bar = tui_design().drawing.card_bar
        head = f"{bar} {self.mark()} {card.labels.get(self.state, self.state)}"
        where = self._recorded.get("where")
        if isinstance(where, str) and where:  # where the text went (AC218)
            head += _say("card_where", where=where)
        return [
            Text(
                f"{head}   {self.task}",
                style=self.bar_colour(),
                no_wrap=True,
                overflow="ellipsis",
            ),
            Text(f"{bar}   {self.facts_line()}", no_wrap=True, overflow="ellipsis"),
        ]


class KeyFooter:
    """One-line key footer that drops keys when narrow (OMN-26620 AC4)."""

    def render(self, screen: str, width: float = math.inf) -> Text:
        """The hint line: bold keys, muted words, the design's separator. Keys
        drop in the screen's declared order until it fits ``width``; if even one
        does not fit the line is empty."""
        design = tui_design()
        spec = design.footer.screens.get(screen)
        if spec is None:
            return Text()
        keys = list(spec.keys)
        for label in spec.drop_order:
            if len(self._plain(keys, design.footer.separator)) <= width:
                break
            keys = [key for key in keys if key.label != label]
        if len(self._plain(keys, design.footer.separator)) > width:
            return Text()
        line = Text(no_wrap=True)
        for index, key in enumerate(keys):
            if index:
                line.append(design.footer.separator, style=_style("muted"))
            line.append(key.label, style=_style("foreground", "bold"))
            if key.words:
                line.append(f" {key.words}", style=_style("muted"))
        return line

    @staticmethod
    def _plain(keys: list[ModelTuiFooterKey], separator: str) -> str:
        return separator.join(f"{key.label} {key.words}".rstrip() for key in keys)


class _Line(str):
    """One line of the output, readable as text and as ``.text`` (as a log line was)."""

    @property
    def text(self) -> str:
        return str(self)


def _plain_words(content: object) -> str:
    """The words of something written to the output, without styling or markup."""
    if isinstance(content, Text):
        return content.plain
    markup = getattr(content, "markup", None)  # a rich Markdown keeps its source
    if isinstance(markup, str):
        return markup
    return str(content)


class OutputBlock(Static):
    """One written item of the output; its plain words are kept for copying."""

    def __init__(
        self,
        content: VisualType,
        plain: str,
        classes: str = "",
        colours: ModelTuiTheme | None = None,
    ) -> None:
        super().__init__(content, markup=False, classes=classes)
        self.plain = plain
        #: What was written, and the theme colours it was written in, so a
        #: theme change draws it again (Amendment 23, item 44).
        self.source = content
        self.colours = colours

    def restyle(self, colours: ModelTuiTheme) -> None:
        """Draw the block again in ``colours`` (a written line, not a layout)."""
        if (
            isinstance(self.source, Text)
            and self.colours is not None
            and self.colours != colours
        ):
            self.source = recolour(self.source, self.colours, colours)
            self.update(self.source)
        self.colours = colours

    def redraw(self, content: VisualType, plain: str | None = None) -> None:
        """Draw this block again with new content, e.g. /update's moving bar:
        what it copies and what a theme change redraws follow it."""
        self.source = content
        self.plain = _plain_words(content) if plain is None else plain
        self.colours = colours_for(self.app)
        self.update(content)


class OutputPane(VerticalScroll):
    """The output: a stack of blocks that follows the end, with a block cursor.

    alt+up and alt+down walk the blocks, c copies the selected one, any other
    typing goes back to the prompt. The view follows new output until the reader
    scrolls away, and follows again when they submit or return to the prompt.
    """

    can_focus = True

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.cursor: int | None = None
        self._small = False
        #: The answer of the running task, until it is checked.
        self._unchecked: OutputBlock | None = None

    def on_mount(self) -> None:
        self.anchor()

    @property
    def blocks(self) -> list[OutputBlock]:
        return list(self.query(OutputBlock))

    @property
    def lines(self) -> list[_Line]:
        return [
            _Line(line) for block in self.blocks for line in block.plain.split("\n")
        ]

    def write(
        self, content: VisualType, *, kind: str = "", plain: str | None = None
    ) -> None:
        """Add a block. ``kind`` (user, answer, facts) sets how it is spaced and shaded;
        ``plain`` is what copying gives when the block is drawn with a layout."""
        if isinstance(content, RunCard):
            content.small = self._small
        self.mount(
            OutputBlock(
                content,
                plain if plain is not None else _plain_words(content),
                f"{DASH}{kind}" if kind else "",
                colours=colours_for(self.app),
            )
        )

    def unchecked(self, answer: str) -> None:
        """The answer while it is written and checked, marked so; an empty one takes
        it away (OMN-26620 AC196)."""
        block = self._unchecked
        if not answer:
            self._unchecked = None
            if block is not None:
                block.display = False
                block.remove()
            return
        plain = f"{tui_design().activity.unchecked}\n{answer}"
        if block is None:
            self.write(
                answer_renderable(answer, checked=False), kind="answer", plain=plain
            )
            self._unchecked = self.blocks[-1]
        elif block.plain != plain:
            block.redraw(answer_renderable(answer, checked=False), plain)

    def newest_answer(self) -> str:
        """The newest answer as the model wrote it; "" while there is none. One that is
        still being checked is not an answer yet (OMN-26620 AC219)."""
        for block in reversed(self.blocks):
            if (
                block.has_class(f"{DASH}answer")
                and block is not self._unchecked
                and block.display
            ):
                return block.plain
        return ""

    def fit(self, *, small: bool) -> None:
        """A finished task is one line in a small window and a card in a large one
        (OMN-26620 AC199); after a change of size each is drawn again."""
        if small == self._small:
            return
        self._small = small
        for block in self.blocks:
            if isinstance(block.source, RunCard):
                block.source.small = small

    def restyle(self) -> None:
        """The theme changed: every written line in its colours (item 44)."""
        colours = colours_for(self.app)
        for block in self.blocks:
            block.restyle(colours)

    def clear(self) -> None:
        self.cursor = None
        self.remove_children()

    def select(self, index: int | None) -> None:
        blocks = self.blocks
        self.cursor = index
        for position, block in enumerate(blocks):
            block.set_class(position == index, "-cursor")
        if index is not None and 0 <= index < len(blocks):
            self.release_anchor()
            self.scroll_to_widget(blocks[index], animate=False)

    def follow(self) -> None:
        """Clear the cursor and follow the end of the output again."""
        self.select(None)
        self.anchor()
        self.scroll_end(animate=False)

    def step(self, delta: int) -> None:
        """Move the cursor; past the last block returns to the prompt."""
        blocks = self.blocks
        if not blocks:
            return
        if self.cursor is None:
            if delta > 0:
                return
            target = len(blocks) - 1
        else:
            target = self.cursor + delta
        if target >= len(blocks):
            self.leave()
            return
        self.select(max(target, 0))
        self.focus()

    def leave(self) -> None:
        self.follow()
        self.app.query_one("#prompt", Input).focus()

    def on_key(self, event: events.Key) -> None:
        if self.cursor is None:
            return
        blocks = self.blocks
        if event.key == "c" and 0 <= self.cursor < len(blocks):
            self.app.copy_to_clipboard(blocks[self.cursor].plain)
            event.stop()
            event.prevent_default()
        elif event.key == "escape":
            self.leave()
            event.stop()
            event.prevent_default()
        elif event.is_printable and event.character:
            self.leave()
            self.app.query_one("#prompt", Input).insert_text_at_cursor(event.character)
            event.stop()
            event.prevent_default()


def _draw_diagram(design: Any, tick: int = 0) -> Text:
    """Your task, through onex, out to three outcomes (operator design
    2026-12-06; drawn by cli_welcome_cards)."""
    return flow_diagram(design, tick)


def welcome_renderable(
    tick: int = 0, *, diagram: bool = True, brand_line: bool = True, lines: bool = True
) -> Text:
    """The pixel wordmark, the brand line with the version, the headline and the
    subline, then the routing diagram; all centred. Without lines, the wordmark alone."""
    design = tui_design()
    welcome = design.welcome
    letter_rows = len(next(iter(welcome.letters.values())))
    text = Text(justify="center", no_wrap=True)
    for row in range(letter_rows):
        for position, char in enumerate(welcome.order):
            style = _style(welcome.letter_styles[position], "bold")
            for cell in welcome.letters[char][row]:
                text.append(
                    welcome.pixel if cell == "#" else " " * len(welcome.pixel), style
                )
            if position < len(welcome.order) - 1:
                text.append(" " * welcome.letter_gap)
        text.append("\n")
    if not lines:
        text.right_crop()
        return text
    text.append("\n")
    public = _version().split("+")[0]  # the build label is internal
    # With no onex version known, the brand ends at its name (2026-12-06).
    brand = (
        welcome.brand.format(version=design.header.version.format(version=public))
        if public
        else re.sub(r"\W+$", "", welcome.brand.partition("{version}")[0])
    )
    if brand_line:
        text.append(
            f"{welcome.brand_rule}  {brand}  {welcome.brand_rule}\n\n", _style("muted")
        )
    text.append(welcome.headline + "\n", _style("foreground", "bold"))
    text.append(welcome.subline, _style("muted"))
    if diagram:
        text.append("\n\n")
        text.append_text(_draw_diagram(design, tick))
    return text


def activity_renderable(frame: str, verb: str, seconds: int, tokens: str = "") -> Text:
    """The live line: the spinner in the brand colour, the verb bold, the rest muted."""
    activity = tui_design().activity
    line = (activity.line_tokens if tokens else activity.line).format(
        frame=frame, verb=verb, seconds=seconds, tokens=tokens
    )
    head = f"{frame} {verb}{tui_design().drawing.ellipsis}"
    text = Text()
    if line.startswith(head):
        text.append(frame, _style("primary", "bold"))
        text.append(line[len(frame) : len(head)], _style("foreground", "bold"))
        text.append(line[len(head) :], _style("muted"))
    else:
        text.append(line, _style("accent", "bold"))
    return text


def flow_renderable(tick: int, stops: Sequence[str]) -> Text:
    """The task's path, ``stop ──●──▶ stop``: the dot moves one step a tick,
    stop to stop, and each stop it has reached shows in the brand colour."""
    gap = tui_design().activity.flow_gap
    legs = max(len(stops) - 1, 1)
    span = (gap - 1) * legs
    at = tick % span
    leg, step = divmod(at, gap - 1)
    text = Text(no_wrap=True)
    for index, stop in enumerate(stops):
        reached = index <= leg
        text.append(
            stop,
            _style("primary", "bold") if reached else _style("foreground", "bold"),
        )
        if index == len(stops) - 1:
            break
        text.append(" ")
        for position in range(gap - 1):
            if index == leg and position == step:
                text.append(tui_design().glyphs.dot_on, _style("accent", "bold"))
            else:
                text.append(tui_design().drawing.line, _style("muted"))
        text.append(tui_design().drawing.arrow + " ", _style("muted"))
    return text


def _code_colours() -> str:
    """Code colours that can be read on this theme: light text means a dark one."""
    colours = active_colours()
    if colours.foreground.startswith("ansi_"):
        # An ANSI theme's text is the terminal's own colour, and style() gives
        # a Style object there, not a colour (A23 f12): its dark flag decides.
        light_text = colours.dark
    else:
        light_text = Color.parse(colours.foreground).brightness > 0.5
    return _say("code_colours_dark" if light_text else "code_colours_light")


class _AnswerCode(CodeBlock):
    """Code on the answer's own background, not on a slab of its own. No colour can be
    named for that: the terminal's default is another one than onex's, and a chosen
    answer has its own (OMN-26620 AC219)."""

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> ConsoleResult:
        code = Syntax(
            str(self.text).rstrip(),
            self.lexer_name,
            theme=self.theme,
            word_wrap=True,
        )
        for part in console.render(code, options):
            drawn = part.style
            if drawn is not None:
                drawn = Style(
                    color=drawn.color,
                    bold=drawn.bold,
                    italic=drawn.italic,
                    underline=drawn.underline,
                )
            yield Segment(part.text, drawn, part.control)


class _AnswerHeading(Heading):
    LEVEL_ALIGN = {}


class AnswerMarkdown(Markdown):
    """An answer's markdown with no filled code (operator, 2026-12-01)."""

    elements: ClassVar[dict[str, type[MarkdownElement]]] = {
        **Markdown.elements,
        "heading_open": _AnswerHeading,
        "fence": _AnswerCode,
        "code_block": _AnswerCode,
    }

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> ConsoleResult:
        inline = RichTheme(
            {
                "markdown.code": _style("info", "bold"),
                "markdown.h1": _style("primary", "bold"),
                "markdown.h2": _style("foreground", "bold"),
                "markdown.h3": _style("foreground", "bold"),
                "markdown.h4": _style("muted", "bold"),
                "markdown.h5": _style("muted", "bold"),
                "markdown.h6": _style("muted"),
            }
        )
        with console.use_theme(inline):
            yield from list(super().__rich_console__(console, options))


def answer_renderable(markdown_text: str, *, checked: bool = True) -> Table:
    """An answer: its own icon in the margin, the text beside it. One that has not
    passed its quality check says so first (OMN-26620 AC196)."""
    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(width=1, no_wrap=True)
    grid.add_column(ratio=1)
    if not checked:
        grid.add_row("", Text(tui_design().activity.unchecked, style=_style("warning")))
    grid.add_row(
        Text(icon("answer"), style=_style("primary" if checked else "muted", "bold")),
        AnswerMarkdown(_printable(markdown_text), code_theme=_code_colours()),
    )
    return grid


class DoneTask(NamedTuple):
    """What a task cost and saved in US dollars, each None where nobody measured it,
    whether it ran in OmniNode Cloud, and whether it failed."""

    cost: float | None = None
    saved: float | None = None
    cloud: bool = False
    failed: bool = False


def goodbye(ended: Sequence[DoneTask]) -> list[str]:
    """What stands in the terminal once onex was quit: the tasks done, what was spent and
    saved, and where each can be opened again (AC221). A provider also charges for an
    answer that onex did not take."""
    done = [task for task in ended if not task.failed]
    lost = sum(task.cost or 0 for task in ended if task.failed)
    seen = round(lost, 4)  # less than that is in the sum, but no amount of its own
    if not done and not seen:
        return []
    many = len(done) > 1
    parts = [_say("bye", count=len(done))]
    costs = [task.cost for task in done if task.cost is not None]
    if costs or seen:
        parts.append(_say("bye_spent", cost=shown_money(sum(costs) + lost)))
        if seen:
            parts.append(_say("bye_failed", cost=shown_money(lost)))
        saved = sum(task.saved or 0 for task in done if task.cost is not None)
        if round(saved, 4):
            parts.append(_say("bye_saved", saved=shown_money(saved)))
        if unmeasured := len(done) - len(costs):
            parts.append(_say("bye_unmeasured", count=unmeasured))
    else:
        parts.append(_say("run_cost_unmeasured"))
    lines = [_say("hint_separator").join(parts)]
    in_cloud = sum(task.cloud for task in done)
    if in_cloud < len(done):
        again = "bye_again" if many else "bye_again_one"
        lines.append(_say("bye_again_local" if in_cloud else again))
    if in_cloud and (address := run_environment()[1]):
        lines.append(_say("bye_again_cloud", address=address))
    if not done:
        lines.append(_say("bye_costs"))
    return lines


class RunCard:
    """A finished task's facts in a box under its answer (operator's design,
    2026-12-01). A number nobody measured is never drawn as zero."""

    #: A narrower card puts its facts under each other.
    _WIDE = 72
    #: The least of a name that a small window shows.
    _NAME = 8

    def __init__(
        self, record: Mapping[str, object], saved: float | None, run: str
    ) -> None:
        self._record, self._saved, self._run = record, saved, run
        #: Drawn as one line: the pane it stands in says so.
        self.small = False

    def facts(self) -> tuple[dict[str, str | int | float | None], float | None, str]:
        """What the card is made of, to draw it again after a restart (AC233)."""
        record = {
            name: value
            for name, value in self._record.items()
            if value is None or isinstance(value, str | int | float)
        }
        return record, self._saved, self._run

    def _tokens(self) -> str:
        """The total, or both sides added; one side alone is not a total."""
        total = _finite(self._record.get("total_tokens"))
        if total and total > 0:
            return str(int(total))
        sides = [_finite(self._record.get(k)) for k in ("tokens_in", "tokens_out")]
        known = [int(n) for n in sides if n is not None and n >= 0]
        both = sum(known)
        return str(both) if both and len(known) == len(sides) else ""

    def _percent(self) -> str:
        cost = _measured_cost({"cost_usd": self._record.get("cost")})
        if cost is None or not self._saved or self._saved < 0:
            return ""
        saved = _finite(self._saved)
        if saved is None:
            return ""
        share = 100 * saved / (saved + cost)
        whole = int(share)  # rounded down: 100% only when nothing was paid
        return f"{whole}%" if whole else "<1%"

    def _facts(self) -> list[tuple[str, str, str, str]]:
        """Each fact's icon, word, value and colour; one with no value is left out."""
        cost = self._record.get("cost")
        none = _say("card_unmeasured")
        model = str(self._record.get("model") or "")
        measured = isinstance(cost, float)
        paid = f"${cost:.4f}" if isinstance(cost, float) else none
        loss = self._saved is not None and self._saved < 0
        kept = shown_money(self._saved) if self._saved else ""
        gain = "warning" if loss else "success"
        plain = "foreground" if measured else "muted"
        facts = [
            (_say("card_model_icon"), _say("card_model"), model, "info"),
            (
                _say("card_tokens_icon"),
                _say("card_tokens"),
                self._tokens(),
                "foreground",
            ),
            (_say("card_cost_icon"), _say("card_cost"), paid, plain),
            (
                _say("card_saved_icon"),
                _say("card_saved"),
                kept if measured else none,
                gain if measured else "muted",
            ),
        ]
        return [fact for fact in facts if fact[2]]

    @staticmethod
    def _pill(words: str, role: str) -> Text:
        """Words on the fill the question has. A tint mixed from the theme's
        background is wrong wherever the terminal's own shows through."""
        return Text(words, style=f"{_style(role, 'bold')} on {_style('chip')}")

    def _head(self) -> Table:
        seconds = self._record.get("seconds")
        head = Table.grid(expand=True)
        head.add_column(ratio=1)
        head.add_column(no_wrap=True)
        title = Text(
            f"{tui_design().glyphs.done} {_say('card_done')}",
            style=_style("success", "bold"),
        )
        where = self._record.get("where")
        if isinstance(where, str) and where:  # where the text went (AC218)
            title.append(_say("card_where", where=where), _style("accent", "bold"))
        if self._run:
            branch = tui_design().drawing.branch
            run = _say("card_run", run=self._run.removeprefix("run-"))
            title.append(f"  {branch}  {run}", _style("muted") + " not bold")
        took = (
            _say("card_time", seconds=f"{seconds:.1f}")
            if isinstance(seconds, float)
            else ""
        )
        head.add_row(title, self._pill(took, "foreground") if took else Text(""))
        return head

    def _line(self, width: int) -> Text:
        """The facts in one row, for a small window (OMN-26620 AC199). What has no
        room is left out: the run's name, then what was saved, and the tokens only when
        the shortest name of the model makes no room for them (AC251). Then the names are
        cut in their middle, the model's before the server's. Where the text went is never
        left out (AC218)."""
        facts = {word: (value, role) for _, word, value, role in self._facts()}
        model, _ = facts.get(_say("card_model"), ("", ""))
        tokens, _ = facts.get(_say("card_tokens"), ("", ""))
        cost, paid = facts[_say("card_cost")]
        saved, gain = facts.get(_say("card_saved"), ("", ""))
        if not isinstance(self._record.get("cost"), float):
            cost, saved = _say("run_cost_unmeasured"), ""
        seconds = self._record.get("seconds")
        took = f"{seconds:.1f}" if isinstance(seconds, float) else ""
        run = self._run.removeprefix("run-")
        where = str(self._record.get("where") or "")
        #: Each part, its colour, and its turn to be left out; 0: never.
        parts = [
            (f"{tui_design().glyphs.done} {_say('card_done')}", "success", 0),
            (model, "info", 0),
            (_say("run_tokens", tokens=tokens) if tokens else "", "foreground", 3),
            (_say("run_seconds", seconds=took) if took else "", "foreground", 0),
            (cost, paid, 0),
            (_say("line_saved", saved=saved) if saved else "", gain, 2),
            (where, "accent", 0),
            (_say("card_run", run=run) if run else "", "muted", 1),
        ]
        between = _say("hint_separator")
        shown = [part for part in parts if part[0]]

        def over() -> int:
            return cell_len(between.join(part[0] for part in shown)) - width

        spare = max(cell_len(model) - self._NAME, 0)
        for turn, room in enumerate((0, 0, spare), start=1):
            if over() > room:
                shown = [part for part in shown if part[2] != turn]
        for name in (model, where):  # each keeps its two ends
            if (cut := over()) > 0:
                room = max(cell_len(name) - cut, min(cell_len(name), self._NAME))
                shown = [
                    (cut_middle(Text(name), room).plain, *part[1:])
                    if part[0] == name
                    else part
                    for part in shown
                ]
        line = Text(no_wrap=True, overflow="ellipsis")
        for index, (words, role, _) in enumerate(shown):
            if index:
                line.append(between, _style("muted"))
            line.append(words, _style(role, "bold") if index < 2 else _style(role))
        return line

    @staticmethod
    def _fact(mark: str, word: str, value: str, role: str) -> Table:
        cell = Table.grid(padding=(0, 1))
        cell.add_column(width=1, no_wrap=True)
        cell.add_column(overflow="fold")
        tint = "success" if role == "success" else "info"
        cell.add_row(Text(mark, style=_style(tint)), Text(word, style=_style("muted")))
        cell.add_row("", Text(value, style=_style(role, "bold")))
        return cell

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> ConsoleResult:
        if self.small:
            yield self._line(options.max_width)
            return
        facts = self._facts()
        percent = self._percent()
        mark = (
            self._pill(_say("card_percent", percent=percent), "success")
            if percent
            else Text("")
        )
        grid = Table.grid(expand=True, padding=(0, 1))
        if options.max_width >= self._WIDE:
            branch = tui_design().drawing.branch
            cells: list[RenderableType] = []
            for index, fact in enumerate(facts):
                if index:
                    grid.add_column(width=1, no_wrap=True)
                    cells.append(Text(f"{branch}\n{branch}", style=_style("muted")))
                grid.add_column(ratio=1)
                cells.append(self._fact(*fact))
            if percent:
                grid.add_column(no_wrap=True, vertical="bottom")
                cells.append(mark)
            grid.add_row(*cells)
        else:
            grid.add_column(no_wrap=True)
            grid.add_column(ratio=1, overflow="fold")
            for _, word, value, role in facts:
                words = Text(value, style=_style(role, "bold"))
                if percent and role == "success":
                    words.append("  ").append_text(mark)
                grid.add_row(Text(word, style=_style("muted")), words)
        yield self._head()
        yield Rule(style=_style("muted"))
        yield grid


def task_echo_renderable(task: str) -> Text:
    """The task you typed: the prompt mark in the brand colour, the task in white."""
    text = Text()
    text.append(f"{icon('ask')} ", _style("primary", "bold"))
    text.append(task, _style("foreground", "bold"))
    return text


_FACT_ROLES: dict[str, tuple[str, ...]] = {
    "model": ("accent", "bold"),
    "detail": ("muted",),
    "cost": ("foreground",),
    "saved": ("success",),
}


def facts_renderable(parts: list[tuple[str, str]], run_label: str = "") -> Text:
    """The line under an answer: the model, tokens and time, the cost, and what was saved,
    each in its own colour."""
    text = Text()
    separator = tui_design().drawing.wide_separator
    for index, (value, kind) in enumerate(parts):
        if index:
            text.append(separator, _style("muted"))
        text.append(value, _style(*_FACT_ROLES.get(kind, ("muted",))))
    if run_label:
        text.append(separator + run_label, _style("muted"))
    return text


def guide_text(status: ModelTuiStatus, width: int) -> Text:
    """The Setup guide (A23 item 21, AC133): four numbered cards with each
    step's command and state, in the widest form that fits (operator design
    2026-12-06)."""
    return setup_cards(status, width)


def _bar(fraction: float, width: int) -> str:
    """A horizontal bar with eighth-cell steps."""
    draw = tui_design().drawing
    cells = max(0.0, min(1.0, fraction)) * width
    whole = int(cells)
    part = draw.bar_eighths[int((cells - whole) * 8)] if whole < width else ""
    return (draw.bar_full * whole + part).ljust(width)
