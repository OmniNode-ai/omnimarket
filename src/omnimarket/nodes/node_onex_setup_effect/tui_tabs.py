# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the onex TUI's pages share, the keys window and the sign-in screens."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import re
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple, cast

from pydantic import SecretStr
from rich.cells import cell_len
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.css.query import NoMatches
from textual.screen import ModalScreen, Screen
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import (
    Button,
    Collapsible,
    Input,
    OptionList,
    RadioButton,
    RadioSet,
    Static,
)
from textual.worker import Worker

from omnimarket.enums.enum_dashboard_start_fault import is_dashboard_sentence
from omnimarket.handlers.adapter_terminal_environment import over_ssh
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import SlowJob
from omnimarket.nodes.node_onex_setup_effect.cli_selection import SelectList
from omnimarket.nodes.node_onex_setup_effect.cli_shell import (
    FULL_WIDTH,
    HintLine,
    PageHead,
    TabBar,
    set_button_words,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _LOG,
    _LOGGED_LINES,
    _LOGIN_ARGV,
    _SIGN_IN_CODE_LINE,
    _TOKEN_ARGV,
    ListModels,
    ModelTuiSelection,
    ProtocolTuiRunner,
    TestedCatalog,
    _address_or_key,
    _discovered_models,
    _hint,
    _hosted,
    _key_host,
    _keyed_server,
    _label,
    _list_for_window,
    _listing_problem,
    _log_failed_command,
    _ResultT,
    _say,
    _sign_in_cause,
    _slow_job,
    _step_rail,
    _summary_text,
    _tab_hint,
    signed_in_account,
    stay_signed_in_offered,
)
from omnimarket.nodes.node_onex_setup_effect.tui_offer import OfferingInput
from omnimarket.nodes.node_onex_setup_effect.tui_output import welcome_renderable
from omnimarket.nodes.node_onex_setup_effect.tui_paste import PastedTexts
from omnimarket.nodes.node_onex_sign_in_effect.cli import choose_local_only

if TYPE_CHECKING:
    from textual.geometry import Size


def mount_shell(screen: Screen[Any], current: str) -> None:
    """Dock the D+ tab row and page title on ``screen`` (OMN-26620 AC22)."""
    app = screen.app
    if not isinstance(app, OnexApp):
        return
    screen.add_class("-shelled")
    screen.mount(
        PageHead(
            _page_title(current),
            tui_design().words.get(f"about_{current}", ""),
            app.summary_parts,
        ),
        HintLine(_tab_hint(_hint_key(screen, current))),
        TabBar(
            getattr(screen, "SHELL_TAB", "") or current,
            app.account_words,
            app.open_section,
        ),
        before=0,  # the last is drawn on top
    )
    app.read_sections()
    if hasattr(screen, "usage_read"):  # it shows the order, a test or since when
        app.read_usage_again()


def _hint_key(screen: Screen[Any], current: str) -> str:
    if isinstance(screen, _TabbedScreen):
        return screen.hint_key()
    return f"hint_{current}"


def _page_title(current: str) -> str:
    words = tui_design().words
    return (
        words.get(f"page_{current}") or words.get(f"nav_{current}") or current.title()
    )


class KeysScreen(ModalScreen[None]):
    """?: every key, by the place it works in (AC29)."""

    CSS = """
    KeysScreen { align: center middle; background: $background 70%; }
    #keys-panel { width: 94; max-width: 100%; height: auto; max-height: 100%; border: round $accent; border-title-color: $accent; border-title-style: bold; padding: 1 2; background: $surface; overflow-y: auto; }
    #keys-columns { height: auto; layout: grid; grid-size: 2; grid-gutter: 1 2; grid-rows: auto; }
    KeysScreen.-narrow #keys-columns { grid-size: 1; }
    .keys-group { height: auto; }
    #keys-foot { height: auto; margin-top: 1; color: $muted; }
    /* The other pages' keys, folded under their names (A23 item 35). */
    #keys-others { height: auto; margin-top: 1; }
    KeysScreen Collapsible { height: auto; border: none; padding: 0; margin: 0; background: transparent; }
    KeysScreen Collapsible > Contents { height: auto; padding: 0 0 0 2; }
    KeysScreen CollapsibleTitle { padding: 0; color: $muted; background: transparent; }
    KeysScreen CollapsibleTitle:focus { color: $primary; text-style: bold; background: transparent; }
    KeysScreen CollapsibleTitle:hover { color: $accent; background: transparent; }
    """
    BINDINGS = [Binding("escape,question_mark", "close", "Back", show=False)]

    def __init__(self, *, picker: bool = False, page: str = "") -> None:
        super().__init__()
        self.picker = picker
        #: The page ? was pressed on: its keys come first (Amendment 23, 35).
        self.page = page

    @staticmethod
    def _rows(title: str | None, rows: Sequence[tuple[str, str]]) -> Static:
        text = Text(title or "", style=_style("primary", "bold"))
        for at, (key, words) in enumerate(rows):
            if title or at:
                text.append("\n")
            text.append(f"{key:<11}", style=_style("foreground", "bold"))
            text.append(words, style=_style("muted"))
        return Static(text, classes="keys-group")

    def compose(self) -> ComposeResult:
        panel = VerticalScroll(id="keys-panel", classes="dp-panel")
        groups = tui_design().keys
        mine = next((g for g in groups if self.page and g.page == self.page), None)
        if self.picker:
            panel.border_title = _say(
                "keys_title_page", page=tui_design().picker_keys.title
            )
        elif self.page:
            name = (
                _say("keys_page_main")
                if self.page == "main"
                else _page_title(self.page)
            )
            panel.border_title = _say("keys_title_page", page=name)
        else:
            panel.border_title = _say("keys_title")
        with panel:
            if self.picker:
                with Container(id="keys-columns"):
                    yield self._rows(
                        _say("keys_this_page"), tui_design().picker_keys.rows
                    )
            else:
                # This page, then the keys of everywhere and of the prompt,
                # then every other page folded under its name.
                with Container(id="keys-columns"):
                    if mine is not None:
                        yield self._rows(_say("keys_this_page"), mine.rows)
                    for group in groups:
                        if not group.page or (
                            group.page == "main" and group is not mine
                        ):
                            yield self._rows(group.title, group.rows)
                with Vertical(id="keys-others"):
                    for group in groups:
                        if group.page in ("", "main") or group is mine:
                            continue
                        with Collapsible(
                            title=group.title,
                            collapsed=True,
                            collapsed_symbol=_say("keys_folded"),
                            expanded_symbol=_say("keys_unfolded"),
                        ):
                            yield self._rows(None, group.rows)
            yield Static(
                _say("picker_keys_foot" if self.picker else "keys_foot"),
                id="keys-foot",
            )

    def on_mount(self) -> None:
        self.set_class(self.picker or self.app.size.width < FULL_WIDTH, "-narrow")

    def action_close(self) -> None:
        self.dismiss(None)


# Amended 2026-12-07 (OMN-26620, CodeQL on #7450): plain Callable types. CodeQL
# read the PEP 695 type parameters as locals used before assignment, and ruff
# refuses the older TypeVar form, so the decorator is not generic.
def _when_built(read: Callable[..., None]) -> Callable[..., None]:
    """A read can land while a tab is still being mounted, as when tabs are
    switched quickly. It waits, and is applied once the tab is built; of one
    kind of read, the latest is the one applied (OMN-26620). One that lands
    while the tab is taken down is dropped: some of its parts have gone."""

    @functools.wraps(read)
    def landed(self: _TabbedScreen[Any], /, *args: object, **kwargs: object) -> None:
        if self._pruning:
            return
        if self._built:
            read(self, *args, **kwargs)
        else:
            self._waiting[read.__qualname__] = functools.partial(
                read, self, *args, **kwargs
            )

    return landed


class _TabbedScreen(ModalScreen[_ResultT]):
    """A screen that is one tab of three: Tab and Shift+Tab move between them."""

    TAB: ClassVar[str] = ""
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("tab", "tab(1)", "Next", priority=True, show=False),
        Binding("shift+tab", "tab(-1)", "Previous", priority=True, show=False),
        # Tab moves between the tabs, so the arrows move between a form's
        # fields; a list or an open picker keeps its own arrows.
        Binding("down", "field(1)", "Next field", show=False),
        Binding("up", "field(-1)", "Previous field", show=False),
        Binding("question_mark", "keys", _say("keys_title"), show=False),
    ]

    #: The words key of this page's hint line; "" means ``hint_<TAB>``.
    HINT: ClassVar[str] = ""

    #: True once every part of the tab is mounted.
    _built: bool = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        #: Reads that landed before the tab was built, by kind.
        self._waiting: dict[str, Callable[[], None]] = {}

    def call_after_refresh(
        self, callback: Callable[..., object], *args: Any, **kwargs: Any
    ) -> bool:
        """Not once this page has gone: Textual hands the call to the page that is open
        then, and this one's parts are taken away by that time (OMN-26620 K6)."""

        def call() -> object:
            open_still = self in self.app.screen_stack
            return callback(*args, **kwargs) if open_still else None

        return super().call_after_refresh(call)

    def hint_key(self) -> str:
        return self.HINT or f"hint_{self.TAB}"

    def show_hint(self) -> None:
        """Draw the hint line again, after what its keys do changed."""
        for line in self.query(HintLine):
            line.update(_tab_hint(self.hint_key()))

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page=self.TAB))

    #: The part of the tab the setup fills: under a loading indicator
    #: until the first read lands, so the tab itself opens at once.
    BODY: ClassVar[str] = ""
    #: True while the setup this tab shows has not been read yet.
    reading: bool = False

    #: The row of two side-by-side panels that fit their content and end on
    #: one row (2026-12-05); "" when the page has none.
    PAIR: ClassVar[str] = ""
    #: Lists inside a fitted panel, and the rows of panel around each: a list
    #: longer than the window scrolls inside its panel.
    PAIR_INNER: ClassVar[dict[str, int]] = {}

    def _fit_pair(self) -> None:
        """Each panel of the pair may grow to the rows above the key line; the
        grid row makes the shorter as tall as the taller (2026-12-05)."""
        if not self.PAIR or not self.query(self.PAIR) or not self.query("#hint"):
            return
        row = self.query_one(self.PAIR)
        fitted = not self.has_class("-stacked")
        room = (
            self.query_one("#hint").region.y
            - row.content_region.y
            - row.styles.padding.bottom
        )
        for panel in row.query(".dp-panel"):
            panel.styles.max_height = max(room, 6) if fitted else None
        for selector, frame in self.PAIR_INNER.items():
            for widget in self.query(selector):
                widget.styles.max_height = max(room - frame, 3) if fitted else None

    #: The smallest window a tab is laid out for; below it the tab's parts
    #: would be cut off, so one sentence says so instead.
    MIN_SIZE: ClassVar[tuple[int, int]] = (80, 24)
    #: Below this many rows the tab is short: parts that take extra rows
    #: (a bordered search box, the row of space under it) take one.
    SHORT_HEIGHT: ClassVar[int] = 30

    def action_field(self, step: int) -> None:
        """The next or previous field, stopping at the first and the last: Up
        on the search line used to wrap to the buttons, and Enter there left
        the TUI for guided setup (verify pass 2, 2026-11-26)."""
        chain = self.focus_chain
        if self.focused not in chain:
            self.focus_next() if step > 0 else self.focus_previous()
            return
        at = chain.index(self.focused) + step
        if 0 <= at < len(chain):
            chain[at].focus()

    def on_mount(self) -> None:
        # Runs after the tab's own on_mount (Textual calls each class's).
        if self.TAB:
            mount_shell(self, self.TAB)
        if self.reading and self.BODY:
            self.query_one(self.BODY).loading = True
        self.mount(Static("", id="too-small"))
        self._fit_window()
        self.call_after_refresh(self._fit_pair)
        self._stretch_ready = True
        self.call_after_refresh(self._reach_footer)
        self._built = True
        waiting, self._waiting = self._waiting, {}
        for apply in waiting.values():
            apply()

    def _fit_window(self) -> None:
        width, height = self.app.size
        least_width, least_height = self.MIN_SIZE
        small = width < least_width or height < least_height
        self.set_class(small, "-small")
        self.set_class(height < self.SHORT_HEIGHT, "-short")
        if small:
            self.query_one("#too-small", Static).update(
                Text(
                    _say(
                        "tab_too_small",
                        width=width,
                        height=height,
                        min_width=least_width,
                        min_height=least_height,
                    ),
                    style=_style("warning"),
                )
            )

    #: A refresh landed while the first read was still awaited: it is newer.
    _superseded: bool = False
    #: Which reads have landed and are not drawn yet.
    _first_landed: bool = False
    _refresh_landed: bool = False

    def selection_read(self, selection: ModelTuiSelection) -> None:
        """The first setup read landed after this tab opened: show it, unless a
        refresh has already brought a newer one."""
        if not self._superseded:
            self._selection = selection
        self._first_landed = True
        self._draw_selection()

    @_when_built
    def _draw_selection(self) -> None:
        """Draw ``self._selection``, the latest read, once for all that landed."""
        first, self._first_landed = self._first_landed, False
        refreshed, self._refresh_landed = self._refresh_landed, False
        if first:
            self.reading = False
            self._first_read_applied()
        if refreshed and not (first and self.BODY):
            self._show_selection()

    def _first_read_applied(self) -> None:
        if not self.BODY:
            return
        with contextlib.suppress(NoMatches):
            self.query_one(self.BODY).loading = False
            self._first_read_shown()

    def _first_read_shown(self) -> None:
        self._show_selection()
        self._stretch_ready = True
        self.call_after_refresh(self._reach_footer)

    def action_tab(self, step: int) -> None:
        order: list[str] = [spec.id for spec in tui_design().tabs]
        app = self.app
        # Tab Tab: the second steps on from the tab the first is opening.
        here = (app.tab_pending if isinstance(app, OnexApp) else None) or self.TAB
        target = order[(order.index(here) + step) % len(order)]
        if target == "dashboard" and isinstance(app, OnexApp) and app.must_sign_in():
            # It would not open: step over it, so Tab still reaches the rest.
            target = order[(order.index(here) + 2 * step) % len(order)]
        self._leave(target)

    #: The id of the line this tab shows its notes and outcomes in.
    NOTE: ClassVar[str] = ""
    _busy: bool = False
    #: Whether Esc may stop the running action (a read or a test, never a save).
    stoppable: bool = False
    #: The running action's worker, for Esc to stop, and its chip.
    _action: Worker[None] | None = None
    slow: SlowJob

    def on_resize(self) -> None:
        if self.query("#too-small"):
            self._fit_window()
        self.call_after_refresh(self._fit_pair)
        for panel in self._stretched:  # measured again at the new size
            panel.styles.min_height = None
        self._stretched = []
        self.call_after_refresh(self._reach_footer)

    #: The panels ``_reach_footer`` made taller.
    _stretched: list[Widget] = []

    def _reach_footer(self) -> None:
        """The page's lowest panels reach the row above the key line, as
        Delegation's do (Amendment 23, item 40). A page taller than the
        window scrolls instead, and is left as it is. Run after every layout,
        it settles on one size whatever order the reads land in."""
        hints = self.query("#hint")
        if not hints or self.has_class("-small"):
            return
        # A page with no rows fits its panels to their content instead
        # (screen review R1-13, 2026-12-06).
        rowless = not self.has_rows()
        self.set_class(rowless, "-rowless")
        if rowless:
            for panel in self._stretched:
                panel.styles.min_height = None
            self._stretched = []
            return
        target = hints.first().region.y - 1
        shown = [
            panel
            for panel in self.query(".dp-panel")
            if panel.display and panel.region.area and panel.region.y > 3
        ]
        if not shown:
            return
        lowest = max(panel.region.bottom for panel in shown)
        room = target - lowest
        # Never more than the scrolling body has spare, so nothing below the
        # panel (a note, a hidden panel's margin) is pushed out of sight and
        # no scrollbar appears; a body that came to scroll gives rows back.
        low = next(panel for panel in shown if panel.region.bottom == lowest)
        body = next(
            (
                node
                for node in low.ancestors
                if isinstance(node, Widget)
                and node is not self
                and not isinstance(node, Screen)
                and node.styles.overflow_y in ("auto", "scroll")
            ),
            None,
        )
        if body is not None:
            if body.max_scroll_y > 0:
                room = -body.max_scroll_y if self._stretched else 0
            elif body.scroll_y:
                return
            else:
                drawn = [
                    child.region.bottom + child.styles.margin.bottom
                    for child in body.children
                    if isinstance(child, Widget) and child.display and child.region.area
                ]
                if drawn:
                    room = min(room, body.scrollable_content_region.bottom - max(drawn))
        if not room:
            return
        for panel in shown:
            if panel.region.bottom != lowest or (
                room < 0 and panel not in self._stretched
            ):
                continue
            wanted = max(1, panel.region.height + room)
            if getattr(panel.styles.min_height, "value", None) != wanted:
                panel.styles.min_height = wanted
            if panel not in self._stretched:
                self._stretched = [*self._stretched, panel]

    def _refresh_layout(self, size: Size | None = None, scroll: bool = False) -> None:
        super()._refresh_layout(size, scroll)
        if not scroll and self._stretch_ready:
            self.call_after_refresh(self._reach_footer)

    #: Set once the page is first drawn, so layouts before it are left alone.
    _stretch_ready: bool = False

    def has_rows(self) -> bool:
        """Whether the page has rows to give the room to; a page without
        fits its panels to their content (screen review R1-13, 2026-12-06).
        """
        return True

    def _leave(self, target: str) -> None:
        """Swap this tab for another; this one stays up while the next is read."""
        app = self.app
        if not isinstance(app, OnexApp):
            return
        if self._busy:  # the running action's outcome shows here first
            self._note(_say("still_working"), "warning")
            return
        label = next(
            (t.label.strip() for t in tui_design().tabs if t.id == target), target
        )
        self._note(_say("tab_loading", tab=label))
        app.tab_pending = target
        app.change_page(functools.partial(app.switch_tab, target))

    def still_here(self, why: str) -> None:
        """The page asked for did not open: this one stays and says why."""
        self._note(why, "warning")

    def leave_for(self, name: str) -> None:
        """Swap this page for ``name``, as Tab does."""
        self._leave(name)

    def close_page(self) -> None:
        """Close this page, as Esc does."""
        self._close()

    def at_work(self) -> bool:
        """A read, a test or a save runs here, which closing the page would stop."""
        return self._busy

    def _close(self) -> None:
        """Esc or Cancel closes the tab. While a read or a test runs, Esc stops
        it and the tab stays open; while a save runs, it keeps running."""
        if self._busy:
            action = self._action
            if self.stoppable and action is not None:
                # Once stopped, a second Esc waits for it to unwind.
                self.stoppable = False
                action.cancel()
                self._note(_say("action_stopped"), "warning")
                return
            self._note(_say("still_working"), "warning")
            return
        self.dismiss(cast(_ResultT, None))

    #: The words key of this tab's plain problem sentence (tui_design.yaml).
    PROBLEM: ClassVar[str] = "problem_config"

    def _calm(self, text: Text | str) -> Text | str:
        """A line that carries a raw cause (an errno, a path, an exception or an
        environment name) goes to the log; the screen says what to do instead."""
        plain = text.plain if isinstance(text, Text) else text
        if is_dashboard_sentence(plain):  # they name the log (AC37)
            return text
        if re.search(tui_design().words["raw_text_pattern"], plain):
            _LOG.warning("tab problem: %s", plain)
            return Text(_say(self.PROBLEM), style=_style("warning"))
        return text

    def _problem(self, error: BaseException) -> None:
        """An action or a read raised: log it, tell the user in plain words."""
        _LOG.warning("tab problem: %r", error)
        with contextlib.suppress(NoMatches):
            self._note(Text(_say(self.PROBLEM), style=_style("warning")))

    def _note(self, text: Text | str, style: str = "muted") -> None:
        text = self._calm(text)
        line = text if isinstance(text, Text) else Text(text, style=_style(style))
        self._put_note(self.query_one(self.NOTE, Static), line)

    #: Whether this page's note line gives up its row while it says nothing.
    NOTE_FOLDS: ClassVar[bool] = False

    def _put_note(self, widget: Static, line: Text | str) -> None:
        widget.update(line)
        if self.NOTE_FOLDS:
            widget.display = bool(str(line))
        self._stretch_again()

    def _stretch_again(self) -> None:
        """A note that comes or goes changes the room: the stretched panels
        are measured again, so the note is never pushed out of sight."""
        if not self._stretched:
            return
        for panel in self._stretched:
            panel.styles.min_height = None
        self._stretched = []
        self.call_after_refresh(self._reach_footer)

    def _note_widget(self) -> Static | None:
        found = self.query(self.NOTE)
        return found.first(Static) if found else None

    def action_undo_removal(self) -> None:
        """u, for as long as the last removal can be undone (AC27)."""
        app = self.app
        if isinstance(app, OnexApp) and app.can_undo():
            self._run(lambda app: app.undo_removal())

    def _run(
        self,
        action: Callable[[OnexApp], Awaitable[Text | str | None]],
        *,
        job: str = "job_working",
        spot: Callable[[], Static | None] | None = None,
        stoppable: bool = False,
    ) -> None:
        """Run an action while the tab stays open, then show how it went and
        what is set up now (OMN-23413: only Esc closes a tab). With ``spot``,
        words that already say what runs, the spinner sits there alone: no
        "working" note and no chip (operator 2026-12-05: one busy sign).
        ``stoppable`` is for a read or a test: Esc stops it and the tab stays
        open. A save is never stoppable: stopped part-way it could leave the
        setup half written (OMN-26611 amendment 4); a yes that turns a test into
        one goes through HandlerSetupSaveOnItsWay."""
        app = self.app
        if self._busy or not isinstance(app, OnexApp):
            return
        self._busy = True
        self.stoppable = stoppable
        self._note("" if spot else _say("working_note"))

        async def go() -> None:
            slow = self.slow = _slow_job(
                self,
                job,
                spot or self._note_widget,
                chip=spot is None,
                stoppable=stoppable,
            )
            try:
                outcome = await action(app)
                # The action has ended; Esc must not stop the read that shows it.
                self.stoppable = False
                try:
                    self._selection = await app.load_selection()
                    self._show_selection()
                except Exception as error:
                    # The action worked; only showing it again failed.
                    slow.stop()
                    _LOG.warning("tab problem: %r", error)
                    refresh = _say("problem_refresh")
                    self._note(
                        Text(f"{outcome} {refresh}" if outcome else refresh)
                        if not isinstance(outcome, Text)
                        else Text.assemble(outcome, " ", refresh),
                        "warning",
                    )
                    return
                slow.stop()
                if outcome is not None:
                    self._note(outcome)
            except Exception as error:
                slow.stop()
                self._problem(error)
            finally:
                slow.stop()
                self._busy = False
                self.stoppable = False

        self._action = self.run_worker(go(), exclusive=True, group="tab-action")

    _selection: ModelTuiSelection

    def refresh_selection(self) -> None:
        """Read the setup again in the background and show it (a tab opened
        from the setup as last read)."""
        app = self.app
        if not isinstance(app, OnexApp):
            return

        async def go() -> None:
            try:
                selection = await app.load_selection()
                self._superseded = self.reading
                self._selection = selection
                self._refresh_landed = True
                self._draw_selection()
            except Exception as error:
                self._refresh_failed(error)

        self.run_worker(go(), exclusive=True, group="tab-refresh")

    @_when_built
    def _refresh_failed(self, error: BaseException) -> None:
        self._problem(error)

    def _show_selection(self) -> None:
        """Show ``self._selection`` again after an action changed it."""
        self.query_one("#summary", Static).update(_summary_text(self._selection))


class _Choices(SelectList):
    """Choices, the one Enter takes marked."""

    def __init__(self, words: Mapping[str, str], *, id: str) -> None:
        super().__init__({k: _say(w) for k, w in words.items()}, id=id)


_SIGN_IN_WAIT_LINE = "Waiting for sign-in to complete..."
#: `onex login --create-token` (sign-in node cli.py): its link and code, and its wait (AC15).
_TOKEN_CODE_LINE = re.compile(
    r"To create a long-lived sign-in for .+, open https?://\S+ on any device"
    r" and enter the code \S+|Or open https?://\S+"
)
_TOKEN_WAIT_LINE = "Waiting for you to approve the sign-in..."


class _GateLook(NamedTuple):
    """What the first screen shows beside the choices and what is said there."""

    logo: bool = True
    under_logo: bool = True  # the two lines under it
    about: bool = True
    keys: bool = True
    roomy: bool = False  # more free rows, and the line with the version


#: The first one that fits the window is taken: what is missed least goes first.
_GATE_LOOKS = (
    _GateLook(roomy=True),
    _GateLook(),
    _GateLook(about=False),
    _GateLook(under_logo=False),
    _GateLook(under_logo=False, about=False),
    _GateLook(under_logo=False, about=False, keys=False),
    _GateLook(logo=False),
    _GateLook(logo=False, about=False),
    _GateLook(logo=False, about=False, keys=False),
)
_GATE_PARTS = "#gate-mark, #gate-about, #gate-title, #gate-choices, #gate-typed, #gate-said, #gate-update, #gate-keys"


class SignInScreen(Screen[None]):
    """The first screen while nobody is signed in (OMN-25070): how to start (OMN-26620
    AC216). From /login it is the sign-in itself.

    It closes only when the stored sign-in is there, never on what a command said.
    """

    CSS = """
    SignInScreen { background: $background; align: center middle; }
    #gate-mark, #gate-about, #gate-title, #gate-said, #gate-update, #gate-keys { width: 100%; height: auto; padding: 0 2; text-align: center; }
    #gate-row, #gate-update, #gate-keys { margin-top: 1; }
    #gate-update { display: none; }
    #gate-about, #gate-said.-quiet, #gate-keys { color: $text-muted; }
    #gate-title { text-style: bold; }
    #gate-row { width: 100%; height: auto; align-horizontal: center; }
    #gate-choices, #gate-typed { width: 84; max-width: 100%; height: auto; }
    #gate-choices { border: round $primary; background: $background; overflow-y: hidden; }
    #gate-choices > .option-list--option { padding: 0; }
    #gate-typed { padding: 0 4; }
    """
    # No ? here: the sign-in gate wins, no window opens behind it (A23 f12,
    # test_g1_no_key_gets_past). The other dialogs keep ? (A23 f4, item 1).
    BINDINGS = [
        Binding("escape", "cancel", show=False),
        # Priority: Enter with something typed runs it; with nothing typed it
        # chooses, as the list would (OMN-25070 0.0.4, B1).
        Binding("enter", "enter", show=False, priority=True),
        Binding("backspace", "erase", show=False, priority=True),
    ]

    def __init__(
        self, *, again: bool = False, replaces: bool | None = None, token: bool = False
    ) -> None:
        super().__init__()
        #: OMN-27629 AC15: this sign-in makes the long-lived token.
        self._token = token
        #: What was typed here: only /update and quit run behind this screen.
        self._typed = ""
        #: Opened from /login or Settings: it starts at once, and Close keeps onex.
        self.again = again
        #: Whether it replaces a sign-in that exists (`onex login --again`).
        self._replaces = again if replaces is None else replaces
        self._heard: list[str] = []
        self._raw: deque[str] = deque(maxlen=_LOGGED_LINES)
        self._signing = False

    def compose(self) -> ComposeResult:
        yield Static(id="gate-mark")
        yield Static(_say("gate_about"), id="gate-about")
        yield Static(id="gate-title")
        with Vertical(id="gate-row"):
            yield SelectList(self._ways(), id="gate-choices")
            yield Static(id="gate-typed")
        yield Static(id="gate-said")
        yield Static(id="gate-update")
        yield Static(_say("gate_keys"), id="gate-keys")

    def _ways(self) -> dict[str, str | Text]:
        """What can be chosen, each with what it means beside it."""
        if self.again:
            return {"sign-in": _say("gate_sign_in_again"), "exit": _say("gate_close")}
        # OMN-27629: sign-in is optional for local work.
        ways = {"local": "gate_local", "sign-in": "gate_sign_in", "exit": "gate_exit"}
        room = max(cell_len(_say(word)) for word in ways.values()) + 3
        width = self.app.size.width
        size = "_narrow" if width < _TabbedScreen.MIN_SIZE[0] else ""
        return {
            way: Text(_say(word), "bold")
            if way == "exit" or width < tui_design().welcome.logo_min_width
            else Text.assemble(
                (_say(word).ljust(room), "bold"),
                (_say(f"{word}_text{size}"), _style("muted")),
            )
            for way, word in ways.items()
        }

    def on_mount(self) -> None:
        if self.again:
            # /login's box was the question; this is the answer.
            self._choices(False)
            self.call_after_refresh(self._begin)
        else:
            app = cast(OnexApp, self.app)
            self.say(app.gate_notice or _say("gate_please"), quiet=not app.gate_notice)
            app.gate_notice = ""
            self._choices(True)

    def on_resize(self) -> None:
        choices = self.query_one("#gate-choices", SelectList)
        marked = choices.highlighted
        choices.set_labels(self._ways())
        choices.highlighted = marked
        self._fit()

    def _fit(self) -> None:
        """Show all that the window has room for (OMN-26620 AC216, AC228)."""
        welcome = tui_design().welcome
        width, height = self.app.size
        small = width < welcome.logo_min_width or height < welcome.logo_min_height
        for look in _GATE_LOOKS:
            if small and look.logo:
                continue
            self._show(look)
            if self._rows() <= height:
                # No scroll bar, whose columns would break a line and so keep the bar.
                self.styles.overflow_y = "hidden"
                break
        else:
            self.styles.overflow_y = "auto"

    def _show(self, look: _GateLook) -> None:
        free = 2 if look.roomy else 1
        for part in ("#gate-about", "#gate-title", "#gate-said"):
            self.query_one(part).styles.margin = (free, 0, 0, 0)
        choices = self.query_one("#gate-choices")
        narrow = self.app.size.width < _TabbedScreen.MIN_SIZE[0]
        choices.styles.padding = (free - 1, 1 if narrow else free)
        mark = self.query_one("#gate-mark", Static)
        mark.display = look.logo
        mark.update(
            welcome_renderable(
                diagram=False, brand_line=look.roomy, lines=look.under_logo
            )
        )
        self.query_one("#gate-about").display = look.about
        self.query_one("#gate-keys").display = look.keys and choices.display

    def _rows(self) -> int:
        """How many rows all parts take as they are now, with the free ones between them."""
        size = self.app.size
        rows = self.query_one("#gate-row").styles.margin.top
        for part in self.query(_GATE_PARTS):
            if part.display:
                edge, own = part.styles.gutter, part.styles.width
                wide = int(own.resolve(size, size)) if own else size.width
                inside = min(wide, size.width) - edge.width
                rows += part.styles.margin.top + edge.height
                rows += part.get_content_height(size, size, inside)
        return rows

    def update_says(self, said: Text | None) -> None:
        """The line of an update whose window is closed (AC232). What a sign-in says, its
        link among it, keeps its own place."""
        parts = f"{_GATE_PARTS}, #gate-row"
        if len(self.query(parts)) <= parts.count(","):
            return  # it opens or closes
        line = self.query_one("#gate-update", Static)
        before = line.content if line.display else None
        if said != before:
            line.display = said is not None
            line.update(said or "")
            self._fit()

    @property
    def waits(self) -> bool:
        """Whether a sign-in is on its way here."""
        return self._signing

    def say(self, text: str | Text, *, quiet: bool = False) -> None:
        self.query_one("#gate-said", Static).set_class(quiet, "-quiet")
        shown = Text(text) if isinstance(text, str) else text.copy()
        shown.highlight_regex(r"https?://\S+", _style("accent") + " underline")
        shown.highlight_regex(
            r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b(?! *\S*/)", _style("accent")
        )
        self.query_one("#gate-said", Static).update(shown)
        self._fit()

    def _choices(self, shown: bool) -> None:
        """The choices are for when no sign-in is waiting."""
        box = self.query_one("#gate-choices", OptionList)
        box.display = shown
        self.query_one("#gate-title", Static).update(
            _say("gate_title" if shown and not self.again else "gate_signing")
        )
        self._fit()
        if shown:
            box.focus()

    def _begin(self) -> None:
        app = cast(OnexApp, self.app)
        if self not in app.screen_stack:
            return  # left before it began: no sign-in behind a closed window
        if not app.busy():
            argv = (*_LOGIN_ARGV, "--again") if self._replaces else _LOGIN_ARGV
            self._signing = True  # from now on Esc stops the sign-in
            app.run_sign_in(self, _TOKEN_ARGV if self._token else argv)
        elif not self._signing:
            # Another task is running: the choices stay, Esc leaves that task alone.
            self.say(_say("task_running"))
            self._choices(True)

    def _can_type(self) -> bool:
        return not self.again and not self._signing

    def _show_typed(self) -> None:
        self.query_one("#gate-typed", Static).update(
            Text(f"{tui_design().glyphs.prompt} {self._typed}") if self._typed else ""
        )
        self._fit()

    def on_key(self, event: events.Key) -> None:
        if self._can_type() and event.is_printable and event.character:
            event.stop()
            self._typed += event.character
            self._show_typed()

    def action_erase(self) -> None:
        if self._typed and self._can_type():
            self._typed = self._typed[:-1]
            self._show_typed()

    async def action_enter(self) -> None:
        if not self._typed or not self._can_type():
            self.query_one("#gate-choices", OptionList).action_select()
            return
        typed, self._typed = self._typed, ""
        self._show_typed()
        await cast(OnexApp, self.app).run_typed(typed)

    def action_cancel(self) -> None:
        app = cast(OnexApp, self.app)
        if self._typed:
            self._typed = ""
            self._show_typed()
        elif self.again and not self._signing:
            self.dismiss()
        else:
            app.cancel_task()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        app = cast(OnexApp, self.app)
        if event.option_id == "exit" and self.again:
            self.dismiss()
        elif event.option_id == "exit":
            app.cancel_task()
            app.exit(0)
        elif event.option_id == "local":
            choose_local_only()
            app.toast(_say("gate_local_toast"), "success")
            self.dismiss()
        else:
            self._begin()

    def _hear(self, line: str) -> None:
        self._raw.append(line)
        if line in (_SIGN_IN_WAIT_LINE, _TOKEN_WAIT_LINE) or (
            line.isprintable()
            and (_SIGN_IN_CODE_LINE.fullmatch(line) or _TOKEN_CODE_LINE.fullmatch(line))
        ):
            self._heard.append(line)
            self.say("\n".join([*self._heard[-6:], *_sign_in_wait_hints()]))

    def _stopped(self, words: str) -> None:
        way = _say("gate_sign_in_again" if self.again else "gate_sign_in")
        self.say(_say(words, choice=way))
        self._choices(True)

    def _failed(self) -> None:
        again = cast(OnexApp, self.app).sign_command_failed("login")
        # A23 item 22 (AC134): a known cause is said as itself, every time.
        cause = _sign_in_cause("\n".join(self._raw))
        self._stopped(cause or ("gate_failed_again" if again else "gate_failed"))

    async def sign_in(self, runner: ProtocolTuiRunner, argv: tuple[str, ...]) -> None:
        self._heard = []
        self._raw.clear()
        self._choices(False)
        self.say("\n".join(_sign_in_wait_hints()))
        self._signing = True
        try:
            code = await runner.stream(argv, self._hear)
        except asyncio.CancelledError:
            if self.is_attached:
                self._stopped("gate_cancelled")
            raise
        except OSError:
            _LOG.debug("the sign-in could not start", exc_info=True)
            self._failed()
            return
        finally:
            self._signing = False
        if code or signed_in_account() is None:
            _log_failed_command("login", code, self._raw)
            self._failed()
            return
        app = cast(OnexApp, self.app)
        app.sign_command_worked("login")
        app.toast(
            _say("stay_done_toast" if self._token else "signed_in_toast"), "success"
        )
        app.show_account(signed_in_account())
        app.refresh_status_soon()
        self.again = False
        app.sync_gate()
        if not self._token:
            # OMN-27629 AC15: then the long-lived sign-in, as onex setup offers it.
            app.call_later(app.offer_stay_signed_in)


def _sign_in_wait_hints() -> list[str]:
    """Under a waiting sign-in: how to leave, and over ssh, where the link
    opens (AC44). An ssh session cannot open a browser on this machine."""
    hints = [_say("gate_wait_cancel")]
    if over_ssh():
        hints.append(_say("gate_wait_any_device"))
    return hints


class SignedInScreen(ModalScreen[str | None]):
    """/login while signed in: who it is, the choice to sign in again, and for a
    short sign-in, to stay signed in (OMN-27629 AC15). Dismissed with the choice."""

    CSS = """
    SignedInScreen { align: center bottom; background: $background 60%; }
    #si-box { width: 100%; height: auto; border: round $border; padding: 0 2; margin: 0 1 1 1; background: $background; }
    #si-account, #si-keys { color: $text-muted; }
    #si-account, #si-choices { margin-top: 1; }
    #si-keys { margin-top: 1; }
    #si-choices { height: auto; max-height: 4; border: none; background: $background; padding: 0; }
    #si-choices > .option-list--option { padding: 0; }
    """
    BINDINGS = [
        Binding("escape", "close", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        # ? works in every window, dialogs too (A23 f4, item 1).
        self.app.push_screen(KeysScreen(page="main"))

    def __init__(self, account: str) -> None:
        super().__init__()
        self._account = account

    def compose(self) -> ComposeResult:
        with Vertical(id="si-box"):
            yield Static(_say("signed_in_title"), id="si-title")
            yield Static(
                Text(_say("signed_in_as", account=self._account)), id="si-account"
            )
            choices = {"again": "signed_in_again"}
            if stay_signed_in_offered():
                choices["stay"] = "signed_in_stay"
            choices["close"] = "gate_close"
            yield _Choices(choices, id="si-choices")
            yield Static(_say("signed_in_keys"), id="si-keys")

    def on_mount(self) -> None:
        self.query_one("#si-choices", OptionList).focus()

    def action_close(self) -> None:
        self.dismiss(None)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(event.option_id)


class YesNoScreen(ModalScreen[bool]):
    """A question over the page, at the bottom, answered "no" by default and by Esc. The
    messages of the app would lie over its text there, so they are not drawn meanwhile."""

    CSS = """
    YesNoScreen Toast { visibility: hidden; }
    YesNoScreen { align: center bottom; background: $background 60%; }
    YesNoScreen > Vertical { width: 100%; height: auto; border: round $border; padding: 0 2; margin: 0 1 1 1; background: $background; }
    YesNoScreen .ask-keys { color: $text-muted; }
    YesNoScreen Static, YesNoScreen OptionList { margin-top: 1; }
    YesNoScreen OptionList { height: auto; max-height: 4; border: none; background: $background; padding: 0; }
    YesNoScreen OptionList > .option-list--option { padding: 0; }
    """
    SCOPED_CSS = False  # else the rules name no subclass
    AUTO_FOCUS = "OptionList"
    BINDINGS = [
        Binding("escape", "not_now", show=False),
        Binding("question_mark", "keys", show=False),
    ]
    #: The start of the widgets' ids, the words keys of the text, and of the choices.
    NAME: ClassVar[str]
    SAYS: ClassVar[tuple[str, ...]]
    CHOICES: ClassVar[dict[str, str]]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="main"))

    def __init__(self, **names: str) -> None:
        super().__init__()
        self._names = names

    def compose(self) -> ComposeResult:
        with Vertical():
            said = "\n\n".join(_say(words, **self._names) for words in self.SAYS)
            yield Static(Text(said), id=f"{self.NAME}-said")
            yield _Choices(self.CHOICES, id=f"{self.NAME}-choices")
            yield Static(_say("signed_in_keys"), classes="ask-keys")

    def action_not_now(self) -> None:
        self.dismiss(False)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(event.option_id == "yes")


class StaySignedInScreen(YesNoScreen):
    """After a sign-in that is the short kind: the long-lived token, as onex setup
    offers it, Not now by default (OMN-27629 AC15, screen 1)."""

    NAME = "stay"
    SAYS = ("signed_in_as", "stay_question")
    CHOICES = {"no": "stay_not_now", "yes": "stay_yes"}


class KeyInCloudScreen(YesNoScreen):
    """A provider's key passed its test: use it for cloud tasks too, Not now by
    default (OMN-27629 AC16), in the words of `onex models cloud add` (OMN-28737)."""

    NAME = "in-cloud"
    SAYS = ("in_cloud_box",)
    CHOICES = {"no": "in_cloud_not_now", "yes": "in_cloud_yes"}


class ComputerOnPageScreen(YesNoScreen):
    """What everyone in the account will see of this computer, before its first list leaves
    (OMN-28737 AC10). Esc closes it too, and then nothing leaves."""

    NAME = "on-page"
    SAYS = ("on_page_box",)
    CHOICES = {"yes": "on_page_ok"}


class KeyScreen(ModalScreen[str | None]):
    """A provider's key, or a server's URL, asked in a window over the providers
    table (operator 2026-11-26: "if that is not configured then api key enter
    pop window open"). Where the key goes and where to create one show first,
    both written from the provider's official docs; the key is checked as it
    is typed; Enter or Save returns it, Esc or Cancel returns nothing."""

    CSS = """
    KeyScreen { align: center middle; background: $background 60%; }
    /* On the page's own ground, with a margin to the page's frame at 80
       columns (screen review R1-09). */
    #ks-box { width: 78; max-width: 90%; height: auto; border: round $primary; border-title-color: $primary; border-title-style: bold; padding: 1 2; background: $background; }
    #ks-rail { height: 1; margin-bottom: 1; }
    #ks-host, #ks-hint, #ks-examples { height: auto; color: $text-muted; }
    #ks-examples { margin-top: 1; }
    #ks-box .-empty { display: none; }
    #ks-row, #ks-key-row { height: 3; margin-top: 1; border: round $border; border-title-color: $text-muted; }
    #ks-row:focus-within, #ks-key-row:focus-within { border: round $primary; }
    #ks-key { width: 1fr; height: 1; border: none; padding: 0 1; background: transparent; }
    #ks-field { width: 1fr; height: 1; border: none; padding: 0 1; background: transparent; }
    #ks-mark { width: auto; padding: 0 1; }
    #ks-check { height: auto; color: $text-muted; }
    #ks-buttons { height: 1; margin-top: 1; align-horizontal: right; }
    #ks-buttons Button { height: 1; min-width: 10; border: none; margin: 0 0 0 2; }
    """
    BINDINGS = [
        Binding("escape", "close", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="config"))

    def __init__(
        self,
        provider: str,
        *,
        change: bool,
        runner: ProtocolTuiRunner,
        list_models: ListModels | None,
        url: str | None = None,
    ) -> None:
        super().__init__()
        self._provider = provider
        self._change = change
        self._runner = runner
        self._list_models: ListModels = list_models or _list_for_window
        self._url = url
        self._timer: Timer | None = None
        #: The value whose check passed; only it can be saved (AC61, AC52).
        self._passed: str | None = None
        self.tested_catalog: TestedCatalog | None = None
        self._testing: str | None = None
        #: Enter came before the check ended: save when it passes.
        self._save_when_passed = False
        #: A Save that passed while a window over this one was open.
        self._passed_under: str | None = None

    @property
    def _busy(self) -> bool:
        """A Save waiting on its check is this window's job: Ctrl+C asks before
        it is cut (AC39). A check nobody asked to save is not."""
        return self._save_when_passed

    def on_screen_resume(self) -> None:
        kept, self._passed_under = self._passed_under, None
        if kept is not None and kept == self._passed:
            self.dismiss(_address_or_key(kept))

    def forget_save(self) -> None:
        """Stop it and quit: a Save still checked, or passed under the
        question, is not kept (AC39)."""
        self._save_when_passed = False
        self._passed_under = None

    def compose(self) -> ComposeResult:
        hosted = _hosted(self._provider)
        yield HintLine(_tab_hint("add_key_hint"))
        with Vertical(id="ks-box"):
            if not self._change:
                yield Static(_step_rail(self._provider), id="ks-rail")
            host = _key_host(self._provider) if hosted else None
            yield Static(
                _say("card_host", host=host) if host else "",
                id="ks-host",
                classes="" if host else "-empty",
            )
            yield Static(_hint(self._provider), id="ks-hint")
            with Horizontal(id="ks-row"):
                yield Input(
                    value="" if hosted else (self._url or ""),
                    placeholder=_say(
                        "key_placeholder"
                        if hosted
                        else "url_placeholder_hosted"
                        if _keyed_server(self._provider)
                        else "url_placeholder"
                    ),
                    password=hosted,
                    id="ks-field",
                )
                yield Static("", id="ks-mark")
            if _keyed_server(self._provider):  # its key, under its address
                with Horizontal(id="ks-key-row"):
                    yield Input(
                        placeholder=_say("key_placeholder"), password=True, id="ks-key"
                    )
            elif not hosted:  # OMN-27629 AC16: what an address looks like
                yield Static(Text(_say("local_examples")), id="ks-examples")
            yield Static("", id="ks-check", classes="-empty")
            with Horizontal(id="ks-buttons"):
                yield Button(_say("button_cancel"), id="ks-cancel")
                yield Button(
                    _say("button_save" if self._change else "add_test_button"),
                    variant="primary",
                    id="ks-save",
                )

    def on_mount(self) -> None:
        label = _label(self._provider)
        hosted = _hosted(self._provider)
        title = (
            ("key_change_title" if self._change else "key_add_title")
            if hosted
            else "url_add_title"
        )
        self.query_one("#ks-box").border_title = _say(title, provider=label)
        self.query_one("#ks-row").border_title = _say(
            "key_box" if hosted else "add_address"
        )
        for row in self.query("#ks-key-row"):
            row.border_title = _say("key_box")
        self.query_one("#ks-field", Input).focus()
        if not hosted and self._url:
            self._schedule()

    def _value(self) -> str:
        """What was typed: the key, or the address; for OpenAI-compatible the
        address and the key together, so a change to either is a new check."""
        typed = self.query_one("#ks-field", Input).value.strip()
        if _keyed_server(self._provider):
            return typed + "\n" + self._typed_key()
        return typed

    def _typed_key(self) -> str:
        boxes = self.query("#ks-key").results(Input)
        return next((box.value.strip() for box in boxes), "")

    @property
    def entered_key(self) -> SecretStr | None:
        """OpenAI-compatible's key, kept in memory for the models step only."""
        key = self._typed_key()
        return SecretStr(key) if key else None

    def _incomplete(self, value: str) -> bool:
        """An address with no key (or a key with no address) is not checked."""
        if not _keyed_server(self._provider):
            return not value
        address, _, key = value.partition("\n")
        return not address or not key

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        self._passed = None
        self._save_when_passed = False
        self._mark(None, "")
        self._schedule()

    def _schedule(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        self._timer = self.set_timer(tui_design().auto_find_seconds, self._check)

    def _check(self) -> None:
        value = self._value()
        if self._testing == value or self._passed == value:
            return
        if self._incomplete(value) or (
            _hosted(self._provider) and len(value) < tui_design().min_key_length
        ):
            return
        self.run_worker(self._read(value), exclusive=True, group="ks-check")

    async def _read(self, value: str) -> None:
        """Read the model list with what was typed: the key works, or why not (T4)."""
        if self._testing == value or self._passed == value:
            return
        self._testing = value
        self._mark(None, _say("add_testing"))
        failure: str | None = None
        try:
            if _hosted(self._provider):
                listing = await asyncio.to_thread(
                    self._list_models, self._provider, value
                )
                tested: TestedCatalog = listing
                count = len(listing.models)
                ok = listing.outcome == "listed"
                rejected = listing.outcome == "rejected"
                failure = _listing_problem(listing, self._provider)
            else:
                address, _, key = value.partition("\n")
                code, out, _ = await self._runner.capture(
                    ("models", "discover", "--url", address)
                    + (("--api-key",) if key else ())
                    + ("--json",),
                    stdin=key or None,  # the key goes on stdin, never into argv
                )
                _, found = _discovered_models(out)
                tested = tuple(found)
                count, ok, rejected = len(found), not code and bool(found), False
                # Exit 0 is a server that answered (T1-4): it lists nothing.
                failure = _say(
                    "add_server_empty" if not code else "add_server_unreachable"
                )
        except Exception:
            if self.is_mounted and value == self._value():
                self._save_when_passed = False
                self._passed = None
                self._mark(
                    "add_not_tested",
                    _say(
                        "add_unreachable"
                        if _hosted(self._provider)
                        else "add_server_unreachable",
                        provider=_label(self._provider),
                    ),
                )
            return
        finally:
            if self._testing == value:
                self._testing = None
        if value != self._value():  # typed on meanwhile
            return
        self.tested_catalog = tested if ok else None
        self._passed = value if ok else None
        if ok and self._save_when_passed:
            self._save_when_passed = False  # one close, however many checks end
            if self.app.screen is self:
                self.dismiss(_address_or_key(value))
            else:  # closing now would close the window over this one
                self._passed_under = value
            return
        self._save_when_passed = False
        if ok:
            self._mark(
                "key_valid" if _hosted(self._provider) else "url_valid",
                _say("models_available", count=count),
            )
        elif rejected:
            self._mark(
                "add_refused", _say("add_bad_key", provider=_label(self._provider))
            )
        else:
            self._mark(
                "add_not_tested",
                failure or _say("add_unreachable", provider=_label(self._provider)),
            )

    def _mark(self, word: str | None, said: str) -> None:
        with contextlib.suppress(NoMatches):
            mark = self.query_one("#ks-mark", Static)
            if word is None:
                mark.update("")
            else:
                colour = "success" if word in ("key_valid", "url_valid") else "warning"
                mark.update(Text(_say(word), style=_style(colour)))
            if not self._change:
                set_button_words(
                    self.query_one("#ks-save", Button),
                    _say("add_choose_models" if self._passed else "add_test_button"),
                )
            problem = word in ("add_refused", "add_not_tested")
            for examples in self.query("#ks-examples"):
                examples.display = not problem  # at 80x24 there is no room for both
            result = self.query_one("#ks-check", Static)
            result.set_class(not said, "-empty")
            result.update(Text(said, style=_style("warning" if problem else "muted")))
            for rail in self.query("#ks-rail").results(Static):
                rail.update(_step_rail(self._provider, self._passed is not None))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._save()

    def _save(self) -> None:
        """Only a value whose check passed is kept: one not checked yet is
        checked now and kept when it passes; one that failed stays here with
        its reason, and nothing is saved (AC61, AC52)."""
        value = self._value()
        if self._incomplete(value):
            self._mark(None, _say("key_first", provider=_label(self._provider)))
            return
        if value == self._passed:
            self.dismiss(_address_or_key(value))
            return
        self._save_when_passed = True
        if self._timer:
            self._timer.stop()
        if self._testing == value:
            return
        self.run_worker(self._read(value), exclusive=True, group="ks-check")

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "ks-save":
            self._save()
        else:
            self.dismiss(None)


class _Radio(RadioButton):
    """A radio button drawn as one marker, filled or hollow, from the design."""

    DEFAULT_CSS = """
    _Radio { padding: 0; background: transparent; }
    _Radio > .toggle--button { background: transparent; color: $text-muted; }
    _Radio.-on > .toggle--button { color: $primary; }
    _Radio.-selected { background: $boost; }
    """

    @property
    def _button(self) -> Content:
        glyph = _say("radio_on" if self.value else "radio_off")
        return Content.assemble((glyph, self.get_visual_style("toggle--button")))


class Choice(RadioSet):
    """A choice with every option shown and one marked; the TUI has no dropdown.

    Operator 2026-11-13, on a dropdown that showed the chosen mode above a list
    holding it again: "why two?", then "in tui no dropdown at any places,
    instead use radio buttons for visibility". ``value`` is the marked option's
    id, as a Select's was.
    """

    def __init__(
        self, options: list[tuple[str, str]], value: str, *, id: str | None = None
    ) -> None:
        self._ids = [option_id for _, option_id in options]
        #: The marked id. A RadioSet never lets its pressed button be turned off
        #: directly (it turns it back on), so the id is kept here rather than
        #: read from buttons that are mid-change.
        self._value = value if value in self._ids else self._ids[0]
        super().__init__(
            *(
                _Radio(label, value=option_id == self._value, name=option_id)
                for label, option_id in options
            ),
            id=id,
        )

    @property
    def value(self) -> str:
        return self._value

    @value.setter
    def value(self, wanted: str) -> None:
        if wanted not in self._ids:
            raise ValueError(f"{wanted!r} is not one of {self._ids}")
        self._value = wanted
        for button in self.query(RadioButton):
            if button.name == wanted:
                button.value = True  # the RadioSet turns the old one off

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        # A click or a key marked another option; the event goes on to the screen.
        if event.pressed.name:
            self._value = event.pressed.name


class PromptInput(OfferingInput):
    """The task prompt: ? on an empty prompt is the help key, in a task it is
    text. A digit is always text, so a task may start with a number (amendment 13).
    A pasted text of several lines stands in it as one mark (OMN-26620 AC207)."""

    @property
    def _pasted(self) -> PastedTexts:
        return cast("OnexApp", self.app).pasted

    def _on_paste(self, event: events.Paste) -> None:
        event.prevent_default()  # the field itself would keep the first line alone
        event.stop()
        self.replace(self._pasted.stands_for(event.text), *self.selection)

    def _took_mark_out(self, *, left: bool) -> bool:
        """Take the mark beside the cursor out in one piece."""
        place = self._pasted.beside(self.value, self.cursor_position, left=left)
        if place is None or not self.selection.is_empty:
            return False
        self.delete(*place)
        return True

    def action_delete_left(self) -> None:
        if not self._took_mark_out(left=True):
            super().action_delete_left()

    def action_delete_left_word(self) -> None:
        if not self._took_mark_out(left=True):
            super().action_delete_left_word()

    def action_delete_right(self) -> None:
        if not self._took_mark_out(left=False):
            super().action_delete_right()

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "question_mark" and not self.value:
            event.stop()
            event.prevent_default()
            # One keys window everywhere (Amendment 23, item 35); /help still
            # writes the help into the conversation.
            self.app.push_screen(KeysScreen(page="main"))
            return
        await super()._on_key(event)
