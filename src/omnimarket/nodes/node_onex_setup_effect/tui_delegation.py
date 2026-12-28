# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Delegation page of the onex TUI."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping, Sequence
from typing import ClassVar, cast

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.color import Color
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Static, Switch

from omnimarket.nodes.node_onex_setup_effect.cli_delegation_page import switch_box
from omnimarket.nodes.node_onex_setup_effect.cli_selection import prefix
from omnimarket.nodes.node_onex_setup_effect.cli_shell import HintLine, Panel
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import (
    DASH,
    STATE_DONE,
    STATE_OFF,
    STATE_ON,
    DelegationState,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import best_ink
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.cli_toggle import ToggleSwitch
from omnimarket.nodes.node_onex_setup_effect.model_readiness import models_that_can_run
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    ModelTuiDelegationAgent,
    tui_design,
)
from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _CLAUDE_RECHECK_S,
    _LOG,
    _SIGN_IN_STATES,
    _STACK_WIDTH,
    PROFILE_DEVELOPER,
    AgentStore,
    ModelTuiDelegationChoice,
    ModelTuiSelection,
    _delegation_absent,
    _hint_text,
    _say,
    _spinner_frames,
)
from omnimarket.nodes.node_onex_setup_effect.tui_tabs import (
    _TabbedScreen,
    _when_built,
)


class _AgentList(VerticalScroll, can_focus=False):
    """The Delegation tab's agents; the switches take the keyboard, not the
    list, so Up and Down move between switches instead of scrolling."""

    BINDINGS = [
        Binding("down", "screen.field(1)", show=False),
        Binding("up", "screen.field(-1)", show=False),
    ]


class _ClaudeSwitch(ToggleSwitch):
    """Space and Enter toggle Claude Code; Right goes to the first link."""

    BINDINGS = [Binding("right", "screen.focus_models", show=False)]


class _BoxSwitch(_ClaudeSwitch):
    """Claude Code's outlined switch on the single-agent page."""

    DEFAULT_CSS = "_BoxSwitch { width: 14; height: 3; }"

    def draw(
        self,
        on: bool | None,
        word: str,
        paint: Mapping[str, str],
        *,
        phase: int | None = None,
        toward_on: bool = True,
    ) -> None:
        del paint  # outline only: the theme's role colours
        self.on = on
        self.drawn = switch_box(
            on, word, _say, _style, phase=phase, toward_on=toward_on
        )
        self.update(self.drawn)


class _PageLink(Static, can_focus=True):
    """Words that open the page they name, with Enter or a click."""

    BINDINGS = [Binding("enter", "open", show=False)]

    def action_open(self) -> None:
        cast("_TabbedScreen[None]", self.screen).leave_for(str(self.name))

    def on_click(self) -> None:
        self.action_open()


class _NoteBox(VerticalScroll, can_focus=False):
    """The note, scrolled when the window cannot hold all of it."""


class _ClaudePanel(Panel):
    """Page through the words beside the switch, and the note, with the switch
    focused: the switch stays where it is."""

    BINDINGS = [
        Binding("pageup", "page_words(-1)", show=False),
        Binding("pagedown", "page_words(1)", show=False),
    ]

    def action_page_words(self, step: int) -> None:
        for words in self.query("#dsays, #dnote-box"):
            if step < 0:
                words.scroll_page_up(animate=False)
            else:
                words.scroll_page_down(animate=False)


def _fallback_chain(selection: ModelTuiSelection, order: Sequence[str]) -> list[str]:
    """The model tried first and the next one delegation tries; none under Auto,
    where the order is delegation's for each task.

    ``order`` is delegation's own (``selected_model_routes``): a key whose last
    test failed is not in it, a model not yet tested is. Unread, no next model
    is named.
    """
    first = selection.first
    if first is None:
        return []
    chosen = first[1]
    if not order:
        names = [chosen]
    elif chosen in order:
        names = [chosen, *[m for m in order if m != chosen][:1]]
    else:  # the chosen model is not routed: delegation starts without it
        names = list(order[:2])
    return [name.rsplit("/", 1)[-1] for name in names]


class DelegationScreen(_TabbedScreen[None]):
    """The agents onex delegates from, each with its own switch (OMN-26688,
    operator 2026-11-26: a picture of an agent list, "do like this", and no
    models here because the Model tab lists them). Claude Code's switch turns
    delegation on and off through its hook (OMN-23413); an agent whose
    integration is in progress switches and is remembered, and sends nothing."""

    CSS = """
    DelegationScreen.-shelled #deleg { padding: 1 0 1 1; overflow-y: auto; scrollbar-size-vertical: 1; }
    #claude-panel, #dsingle, #deleg-route, #deleg-more, #deleg-components { height: auto; }
    #dsays { width: 1fr; height: auto; margin-left: 2; }
    #deleg-route { margin-top: 1; }
    #deleg-first, #deleg-tasks { width: 1fr; height: auto; }
    .deleg-link { width: auto; margin-left: 1; color: $accent; }
    .deleg-link:focus { text-style: underline bold; }
    DelegationScreen.-stacked #deleg-route { margin-top: 0; }
    DelegationScreen.-stacked #dsays { margin-left: 1; }
    /* A short window: see _fit_page. */
    DelegationScreen.-fitted #dsays { overflow-y: auto; scrollbar-size-vertical: 1; }
    DelegationScreen.-fitted #deleg-route { margin-top: 0; }
    #dnote-box { height: auto; overflow-y: auto; scrollbar-size-vertical: 1; }
    #dhead { height: 1; }
    #dtitle { width: 1fr; text-style: bold; color: $foreground; }
    #dcount { width: auto; color: $muted; }
    /* OMN-26688: each switch shows its state; the title line keeps none. */
    #on-state { display: none; }
    #dswitches { display: none; height: 0; }
    /* A thin, quiet scrollbar: the list scrolls on a short window. */
    #agents { height: auto; max-height: 14; scrollbar-size-vertical: 1; scrollbar-color: $border; scrollbar-background: $background; }
    /* One line per agent: its name, then its switch at the right. */
    .agent-row { height: 1; margin: 1 2 0 0; }
    .agent-name { width: 1fr; height: 1; color: $foreground; text-wrap: nowrap; text-overflow: ellipsis; }
    #dlegend { height: 1; color: $muted; }
    .agent-note { height: auto; }
    .hook { height: auto; }
    #claude { height: auto; }
    DelegationScreen.-short .agent-row { margin: 0 2 0 0; }
    #dnote { color: $muted; height: auto; }
    """
    TAB = "delegation"
    NOTE = "#dnote"
    NOTE_FOLDS = True
    #: No models table here (OMN-26688): the agents show while setup is read.
    BODY = ""
    PROBLEM = "problem_delegation"
    BINDINGS = [
        Binding("escape", "cancel", _say("button_cancel")),
        # No Save: a switch applies at once (OMN-26688). ctrl+s stays, not
        # shown, for a state set from code.
        Binding("ctrl+s", "save", _say("button_save"), priority=True, show=False),
        Binding("space", "flip", "Switch", show=False),
    ]

    def __init__(
        self,
        selection: ModelTuiSelection,
        delegation: DelegationState | None = None,
        hooks: dict[str, str] | None = None,
    ) -> None:
        super().__init__()
        self._selection = selection
        #: The state as last read: ``None`` until a read lands, "unknown" when
        #: it failed; neither is drawn as OFF (review 2026-11-15).
        self._saved = delegation
        #: Drawn as it is (OMN-23413, 2026-11-13: hook delegation that was on
        #: once showed off).
        self._enabled = delegation == "hook"
        #: Each hook's installed state, as status read it (OMN-23413).
        self._hooks = dict(hooks or {})
        #: Claude Code's state once the check answers; "checking" until then.
        self._claude_state = "checking"
        self._claude_fix = ""
        #: The state read again disagrees with the switch just made (A23 f3 item 2).
        self._disagrees = False
        #: A switch Claude Code's toggle started is running (OMN-26688).
        self._switching = False
        #: The switch's steps while it runs, [key, state] in order; None when
        #: none show. States: wait, spin, done, fail (operator 2026-12-05).
        self._steps: list[list[str]] | None = None
        self._toward_on = True
        self._frame = 0
        self._motion: Timer | None = None
        self._done_moment = False
        self._done_timer: Timer | None = None
        #: The agents in progress the user switched, as last saved (OMN-26688).
        self._agents = AgentStore.load()

    def _order(self) -> Sequence[str]:
        """Delegation's order as last read."""
        app = self.app
        return app.usage.order if isinstance(app, OnexApp) else ()

    def _single(self) -> bool:
        """Only Claude Code is listed: page 04's one switch and its words."""
        listed = self._listed()
        return len(listed) == 1 and listed[0].live

    def compose(self) -> ComposeResult:
        words = tui_design().delegation
        single = self._single()
        with (
            Container(id="deleg"),
            _ClaudePanel(_say("deleg_claude_code"), id="claude-panel"),
        ):
            with Horizontal(id="dhead"):
                yield Static(Text(words.title), id="dtitle")
                yield Static(self._count_text(), id="dcount")
                yield Static(self._state_text(), id="on-state")
            # The switches hold Claude Code's pending state; its toggle
            # and Space move them.
            with Horizontal(id="dswitches"):
                saved = self._saved_boxes()
                for hook in words.hooks:
                    with Horizontal(classes="hook-switch"):
                        yield Switch(value=saved[hook.key], id=f"use-{hook.key}")
            if single:
                agent = self._listed()[0]
                with Horizontal(id="dsingle"):
                    yield _BoxSwitch(id="dturn", name=agent.key)
                    with Vertical(id="dsays"):
                        yield Static("", id="dsays-head")
                        steps = Static("", id="dsteps")
                        steps.display = False
                        yield steps
                        yield from self._claude_lines()
                        yield Static("", id="hooks-title")
            else:
                with _AgentList(id="agents"):
                    yield from self._agent_rows()
            # What the mark on an agent means, said once (operator
            # 2026-11-26).
            legend = Static(
                Text.assemble(
                    (_say("agent_in_progress_mark"), _style("info")),
                    " = ",
                    _say("agent_in_progress"),
                ),
                id="dlegend",
            )
            legend.display = any(not a.live for a in self._listed())
            yield legend
            note = Static("", id="dnote")
            note.display = False
            with _NoteBox(id="dnote-box"):
                yield note
            with Horizontal(id="deleg-route"):
                yield Static("", id="deleg-first")
                yield _PageLink(
                    Text(_say("delegation_models_link")),
                    id="deleg-models",
                    name="model",
                    classes="deleg-link",
                )
            # What was delegated, and what it saved, is on the dashboard (AC205).
            with Horizontal(id="deleg-more"):
                yield Static(Text(_say("delegation_on_dashboard")), id="deleg-tasks")
                yield _PageLink(
                    Text(_say("delegation_dashboard_link")),
                    id="deleg-dashboard",
                    name="dashboard",
                    classes="deleg-link",
                )

    def action_focus_models(self) -> None:
        self.query_one("#deleg-models").focus()

    def _agent_rows(self) -> ComposeResult:
        for agent in self._listed():
            with Horizontal(classes="agent-row", id=f"row-{agent.key}"):
                yield Static(self._name_text(agent), classes="agent-name")
                switch = _ClaudeSwitch if agent.live else ToggleSwitch
                yield switch(
                    id="dturn" if agent.live else f"agent-{agent.key}",
                    name=agent.key,
                )
            if agent.live:
                yield from self._claude_lines()

    def _claude_lines(self) -> ComposeResult:
        """Under Claude Code, only when something is wrong: its hook, and
        whether Claude Code is there (OMN-23413)."""
        yield Static("", id="deleg-components")
        for hook in tui_design().delegation.hooks:
            line = Static(
                self._hook_text(hook.key),
                id=f"hook-{hook.key}",
                classes="hook agent-note",
            )
            line.display = self._hook_problem(hook.key)
            yield line
        yield Static(
            Text(_say("claude_checking"), style=_style("muted")),
            id="claude",
            classes="agent-note",
        )
        ready = Static(
            "",
            id="claude-off",
            classes="agent-note",
        )
        ready.display = False
        yield ready

    def on_mount(self) -> None:
        spacing = tui_design().spacing
        self.query_one("#claude-panel").styles.padding = (
            spacing.panel_vertical,
            spacing.panel_horizontal,
        )
        self.query_one("#dhead").display = not self._single()
        self._stack()
        self._show_turn()
        self._show_first()
        self.run_worker(self._check_claude(), group="claude", exclusive=True)
        self.set_interval(_CLAUDE_RECHECK_S, self._recheck_claude)
        # What is out of sight is known only once it is laid out, which can be
        # after the focus and the reads that drew the key line.
        self.screen_layout_refresh_signal.subscribe(
            self, lambda _screen: self._laid_out()
        )
        # The switches are drawn in the theme's colours: a new theme redraws them.
        self.app.theme_changed_signal.subscribe(self, lambda _theme: self._redraw())
        self.query_one("#dturn", ToggleSwitch).focus(scroll_visible=False)
        if not self.reading:
            self._empty_note()

    def _redraw(self) -> None:
        self._show_turn()
        self._show_first()

    #: The panel's own lines, around what it holds.
    _PANEL_LINES: ClassVar[int] = 4

    def _put_note(self, widget: Static, line: Text | str) -> None:
        before = str(widget.render())
        super()._put_note(widget, line)
        if str(widget.render()) != before:  # new words are read from the top
            for box in self.query("#dnote-box").results(_NoteBox):
                box.scroll_home(animate=False)
        self._say_claude_once()
        self.call_after_refresh(self._fit_page)

    def _say_claude_once(self) -> None:
        """A missing Claude Code is said in one place, beside the switch: a note
        that only repeats it is not drawn (AC95)."""
        for claude in self.query("#claude").results(Static):
            for box in self.query("#dnote-box").results(_NoteBox):
                note = self.query_one("#dnote", Static)
                box.display = not (
                    self._claude_state == "not_installed"
                    and claude.display
                    and str(note.render()) == str(claude.render())
                )

    @_when_built
    def _fit_page(self) -> None:
        """Keep the switch and the lines under it in sight on any window: the note
        and the words beside the switch scroll in what is left. With room for all
        of it, nothing changes."""
        if not self.query("#deleg-tasks"):
            return  # a fit landing as the tab is taken down
        grid = self.query_one("#deleg")
        says = self.query("#dsays")
        panel, box = self.query_one("#claude-panel"), self.query_one("#dnote-box")
        capped = [*says, *grid.query("#dsingle"), box, panel]
        if not (says and grid.size.height):
            self._unfit(capped)
            return
        note = self.query_one("#dnote")
        note_lines = note.outer_size.height if note.display and box.display else 0
        under = sum(
            line.outer_size.height or 1
            for line in grid.query("#deleg-first, #deleg-tasks")
        )
        switch_lines = self.query_one("#dturn").outer_size.height or 3
        # The state's heading is counted whether or not this fit last drew it.
        head = self.query_one("#dsays-head")
        said = says.first().virtual_size.height + (0 if head.display else 1)
        words = max(switch_lines, said)
        free = grid.outer_size.height - 2  # the page's blank line above and below
        inside = free - self._PANEL_LINES - under
        margin = 0 if self.has_class("-stacked") else 1
        if words + note_lines + margin <= inside:
            self._unfit(capped)
            return
        self.add_class("-fitted")
        # An instruction to install Claude Code or sign it in is read whole,
        # not scrolled to (2026-12-05).
        missing = self._claude_state in ("not_installed", *_SIGN_IN_STATES)
        # A running switch's steps too, or the running one scrolls away
        # (R2-2); once it ends they scroll like any words here.
        whole = missing or self._switching
        # Its heading says what the switch already shows: it goes before a line
        # of the instruction does.
        head.display = not (whole and words > inside)
        held = words - (0 if head.display else 1) if whole else switch_lines
        note_room = max(0, min(note_lines, inside - held))
        lines = max(switch_lines, inside - note_room)
        box.styles.max_height = note_room
        for widget in [*says, *grid.query("#dsingle")]:
            widget.styles.max_height = lines
        panel.styles.max_height = free
        self.call_after_refresh(self.show_hint)

    def _unfit(self, capped: Sequence[Widget]) -> None:
        """Everything at its own height."""
        self.remove_class("-fitted")
        for widget in capped:
            widget.styles.max_height = None
        for head in self.query("#dsays-head"):
            head.display = True
        self.call_after_refresh(self.show_hint)

    #: The key line's words as last drawn.
    _hint_said: str = ""

    def _hint_sentence(self) -> str:
        """The key line, with how to read what is out of sight (W9): Page Down
        pages the words and the note while the keyboard is in their panel."""
        sentence = _say(self.hint_key())
        focused = self.focused
        if (
            focused is not None
            and any(isinstance(w, _ClaudePanel) for w in focused.ancestors)
            and any(
                box.display and box.virtual_size.height > box.size.height > 0
                for box in self.query("#dsays, #dnote-box")
            )
        ):
            separator = _say("hint_separator")
            parts = sentence.split(separator)
            parts.insert(-2, _say("hint_more"))
            sentence = separator.join(parts)
        return sentence

    @_when_built
    def show_hint(self) -> None:
        self._hint_said = self._hint_sentence()
        for line in self.query(HintLine):
            line.update(_hint_text(self._hint_said))

    def _laid_out(self) -> None:
        """Draw the key line again if the layout changed what it should say."""
        if self.query("#dturn") and self._hint_sentence() != self._hint_said:
            self.show_hint()

    def on_resize(self) -> None:
        super().on_resize()
        self._stack()
        self.call_after_refresh(self._resized)

    @_when_built
    def _resized(self) -> None:
        self._fit_page()

    def _stack(self) -> None:
        self.set_class(self.app.size.width < _STACK_WIDTH, "-stacked")

    @_when_built
    def usage_read(self) -> None:
        self._show_first()  # the order is read with the usage
        self.show_hint()

    def _show_first(self) -> None:
        self.call_after_refresh(self._fit_page)
        order = self._order()
        first = self.query_one("#deleg-first", Static)
        if not models_that_can_run(self._selection.entries):
            first.update("")
        elif order:
            name = order[0].rsplit("/", 1)[-1]
            ids = set(order) | {e.model_id for e in self._selection.entries}
            if sum(other.rsplit("/", 1)[-1] == name for other in ids) > 1:
                name = order[0]
            first.update(Text(_say("delegation_first", model=name)))
        else:
            first.update(Text(_say("delegation_order_unknown"), _style("muted")))

    def _show_selection(self) -> None:
        # No summary line here: the switch and the panel say it.
        self._show_turn()
        self._show_first()

    def on_descendant_focus(self, _event: events.DescendantFocus) -> None:
        self._mark_current()
        self.show_hint()

    def _mark_current(self) -> None:
        """Mark the row whose switch has the keyboard, and no other."""
        focused = self.focused
        for agent in self._listed():
            for row in self.query(f"#row-{agent.key}"):
                current = focused is not None and focused.parent is row
                row.set_class(current, "-current")
                name = row.query_one(".agent-name", Static)
                name.update(self._name_text(agent, selected=current))

    def _first_read_applied(self) -> None:
        super()._first_read_applied()
        with contextlib.suppress(NoMatches):
            self._empty_note()
            self._show_first()
            self._show_turn()

    def _empty_note(self) -> None:
        note = self.query_one("#dnote", Static)
        warning = tui_design().delegation.no_models
        if not models_that_can_run(self._selection.entries):
            self._put_note(note, Text(warning, style=_style("info")))
        elif str(note.render()) == warning:
            self._put_note(note, "")

    @staticmethod
    def _name_text(agent: ModelTuiDelegationAgent, *, selected: bool = False) -> Text:
        """Its name; an agent whose integration is in progress carries the
        mark the bottom line explains."""
        text = Text(prefix(selected) + agent.name)
        if not agent.live:
            text.append(" ")
            text.append(_say("agent_in_progress_mark"), style=_style("info"))
        return text

    def _recheck_claude(self) -> None:
        """While Claude Code waits on the user's sign-in, read it again (OMN-27475)."""
        if self._claude_state in _SIGN_IN_STATES and not self._switching:
            self.run_worker(self._check_claude(), group="claude", exclusive=True)

    async def _check_claude(self) -> None:
        """Fill the Claude Code line: shown only when Claude Code is not ready."""
        state, fix = await cast("OnexApp", self.app).claude_code()
        self._claude_state = state
        self._claude_fix = fix
        line, colour = {
            "ready": (_say("claude_ready"), "success"),
            "installed": (_say("claude_installed"), "info"),
            "signed_out": (_say("claude_signed_out"), "warning"),
            "sign_in_needed": (_say("claude_sign_in_needed"), "warning"),
            "keychain_locked": (_say("claude_keychain_locked"), "warning"),
            "not_installed": (_say("claude_missing"), "warning"),
        }.get(state, (_say("claude_unknown"), "warning"))
        # While Claude Code is only installed, Save adds the plugin (the line says so);
        # the CLI's repair sentence is a developer command, so it goes to the log.
        # Signed out: the line says to sign in, so the CLI's sentence would
        # only repeat it. Every other state keeps the CLI's plain next step
        # (OMN-26617).
        # An onex with no delegation files says so before the switch is pressed,
        # never "Ready to connect" (decision A, 2026-12-02). Read before the
        # hint below is blanked: a fresh install reads "installed" here.
        absent = _delegation_absent(fix)
        # Not installed: the line says how to install it; so does the CLI's.
        if (
            fix
            and state in ("not_installed", "installed", *_SIGN_IN_STATES)
            and not absent
        ):
            _LOG.info("claude code hint hidden: %s", fix)
            fix = ""
        if absent:
            line, colour = fix, "warning"
        rendered = line if not fix or absent else f"{line}\n{fix}"
        shown = self._calm(Text(rendered, style=_style(colour)))
        widget = self.query_one("#claude", Static)
        widget.update(shown)
        widget.display = absent or state not in ("ready", "installed")
        if self.query("#dsays"):  # what is said beside the switch depends on it
            self._show_says(*self._claude_look())
        self._say_claude_once()
        self._show_ready()
        self.call_after_refresh(self._fit_page)

    def _ready_words(self) -> tuple[str, str] | None:
        """Under Claude Code: ready, connected, or what is missing, and its colour.

        None while nothing is known yet, and when another line already says it."""
        if self._claude_state not in ("ready", "installed") or self._switching:
            return None
        if _delegation_absent(self._claude_fix):
            return None  # the Claude Code line says it is not in this version
        if self._saved is None:
            return None
        if self._saved == "unknown":
            return None  # the heading says it (screen review R1-06)
        if not models_that_can_run(self._selection.entries):
            return None  # the model warning is already shown below the switch
        plugin = self._claude_state == "ready"
        if not self.any_on():
            # Off with the plugin ready says nothing more than the switch does.
            return None if plugin else ("claude_installed", "info")
        if any(self._hook_problem(h.key) for h in tui_design().delegation.hooks):
            return None
        if not plugin:
            return "claude_no_plugin", "warning"
        if self._hooks.get("plugin") == STATE_ON:
            return None  # the panel already says the plugin is enabled
        # Connected is said only of a hook that was read and is there.
        hooks = tui_design().delegation.hooks
        if self._enabled and any(self._hooks.get(h.key) != "installed" for h in hooks):
            return None if self.reading else ("claude_state_unread", "warning")
        return None  # the panel already says the plugin is enabled

    def _show_ready(self) -> None:
        line = self.query_one("#claude-off", Static)
        found = self._ready_words()
        line.display = found is not None
        if found is not None:
            # Beside the one switch, being ready is plain text, as page 04.
            role = found[1]
            if self._single() and role == "success":
                role = "foreground"
            line.update(Text(_say(found[0]), style=_style(role)))

    @staticmethod
    def _listed() -> list[ModelTuiDelegationAgent]:
        """The agents with a row and a switch of their own."""
        return [a for a in tui_design().delegation.agents if not a.soon]

    def action_flip(self) -> None:
        """Space switches the agent whose switch has the keyboard, and nothing
        else: the links under it do not flip delegation."""
        focused = self.focused
        if isinstance(focused, ToggleSwitch) and focused.id != "dturn":
            self._flip_agent(str(focused.name))
            return
        if isinstance(focused, ToggleSwitch):
            self._flip_claude()

    def on_toggle_switch_pressed(self, event: ToggleSwitch.Pressed) -> None:
        if event.switch.id == "dturn":
            self._flip_claude()
        else:
            self._flip_agent(str(event.switch.name))

    def _flip_claude(self) -> None:
        """Claude Code's switch applies at once: on when it is off, otherwise
        off (OMN-26688: no Save)."""
        if self._busy:
            return
        on = not all(self._boxes().values())
        if on and not models_that_can_run(self._selection.entries):
            self._show_ready()
            words = tui_design().delegation
            # Screen review R1-05: space says what to do first.
            self._note(
                words.state_reading
                if self.reading
                else _say("delegation_add_model_first"),
                "info",
            )
            return
        self.set_all(on)
        self._begin_steps(on)
        self._switching = True
        self._show_turn()
        self._run(self._switch, spot=self._no_spot)

    def _no_spot(self) -> Static | None:
        """A switch shows its own motion and steps: no other spinner or chip."""
        return None

    def _begin_steps(self, on: bool) -> None:
        """The real steps of this switch: Claude Code is checked before it is
        turned on, the onex command runs, the new state is read."""
        if self._done_timer is not None:
            self._done_timer.stop()
        keys = (["check"] if on else []) + ["run", "read"]
        self._steps = [[key, "wait"] for key in keys]
        self._steps[0][1] = "spin"
        self._toward_on = on
        self._done_moment = False
        self._frame = 0
        if self._motion is None:
            self._motion = self.set_interval(
                tui_design().spinner.frame_seconds, self._tick_motion
            )

    def _step_to(self, key: str) -> None:
        """The running step is done; ``key`` runs now."""
        if self._steps is None or not self._switching:
            return  # a save from ctrl+s shows no steps (review R2-1)
        for step in self._steps:
            if step[1] == "spin":
                step[1] = STATE_DONE
            if step[0] == key:
                step[1] = "spin"
        self._show_steps()

    def _running_step(self) -> str | None:
        return next((k for k, s in self._steps or () if s == "spin"), None)

    def reading_state(self) -> None:
        """The onex command ran: the new state is being read now (review F4)."""
        if self._running_step() == "run":
            self._step_to("read")

    def _tick_motion(self) -> None:
        self._frame += 1
        if self._switching:
            with contextlib.suppress(NoMatches):
                switch = self.query_one("#dturn", ToggleSwitch)
                on, word = self._claude_look()
                switch.draw(
                    on,
                    word,
                    self.toggle_paint(on),
                    phase=self._frame,
                    toward_on=self._toward_on,
                )
        self._show_steps()

    def _stop_motion(self) -> None:
        if self._motion is not None:
            self._motion.stop()
            self._motion = None

    def _end_steps(self, failed: bool) -> None:
        """A switch that sent nothing shows no steps (the note says why); one
        that landed ticks them all and says so for a moment; otherwise the
        step that was running is marked failed and the steps stay."""
        if self._steps is None:
            return
        if not any(key == "run" and state != "wait" for key, state in self._steps):
            self._steps = None
            return
        landed = (
            not failed
            and self._saved in (STATE_OFF, "hook")
            and (self._saved == "hook") == self._toward_on
        )
        if landed:
            for step in self._steps:
                step[1] = STATE_DONE
            self._done_moment = True
            self._done_timer = self.set_timer(
                tui_design().delegation.done_seconds, self._after_done
            )
            return
        for step in self._steps:
            if step[1] == "spin":
                step[1] = "fail"
        # Steps after the failed one never ran: they go, so none reads as
        # still to come (operator report 2026-12-06).
        failed_at = next(
            (at for at, (_, state) in enumerate(self._steps) if state == "fail"),
            None,
        )
        if failed_at is not None:
            del self._steps[failed_at + 1 :]

    def _after_done(self) -> None:
        self._done_moment = False
        self._steps = None
        self._done_timer = None
        with contextlib.suppress(NoMatches):
            self._show_turn()

    def _show_steps(self) -> None:
        found = self.query("#dsteps")
        if not found:
            return
        widget = found.first(Static)
        widget.display = self._steps is not None
        if self._steps is None:
            return
        glyphs = tui_design().glyphs
        frames = _spinner_frames()
        lines = Text()
        for key, state in self._steps:
            name = (
                f"deleg_step_run_{STATE_ON if self._toward_on else STATE_OFF}"
                if key == "run"
                else f"deleg_step_{key}"
            )
            mark, mark_style, word_style = {
                STATE_DONE: (glyphs.done, "success", "muted"),
                "spin": (frames[self._frame % len(frames)], "primary", "foreground"),
                "wait": (tui_design().delegation.step_waiting, "muted", "muted"),
                "fail": (glyphs.failed, "error", "error"),
            }[state]
            if lines:
                lines.append("\n")
            lines.append(mark, _style(mark_style, "bold"))
            lines.append(" " + _say(name), _style(word_style))
        widget.update(lines)

    def _flip_agent(self, key: str) -> None:
        """An agent whose integration is in progress: its switch moves and is
        remembered; nothing is sent, and the note says so."""
        on = not self._agents.get(key, False)
        self._agents[key] = on
        AgentStore.save(self._agents)
        self._show_agents()
        name = next(a.name for a in tui_design().delegation.agents if a.key == key)
        said = _say("agent_on_note" if on else "agent_off_note", agent=name)
        self._note(said, "info" if on else "muted")

    async def _switch(self, app: OnexApp) -> Text | str | None:
        """Apply the flip; afterwards the toggle shows the state as read, so a
        switch that failed or was refused shows the state it stayed in."""
        outcome: Text | str | None = None
        try:
            outcome = await self._save(app)
            glyphs = tui_design().glyphs
            failed = str(outcome or "").startswith((glyphs.failed, glyphs.warning))
            if self._running_step() == "run" and not failed:
                self._step_to("read")
            # Switching on installs the plugin, so Claude Code reads ready only
            # now: read it again, or the line under the switch calls the plugin
            # missing.
            with contextlib.suppress(NoMatches):  # the user left this tab
                await self._check_claude()
        finally:
            self._switching = False
            self._stop_motion()
            self._sync_switches()
            self._end_steps(str(outcome or "").startswith(tui_design().glyphs.failed))
            self._show_turn()
        return outcome

    def _sync_switches(self) -> None:
        """Each switch to the state as last read."""
        for key, value in self._saved_boxes().items():
            self.query_one(f"#use-{key}", Switch).value = value

    def set_all(self, value: bool) -> None:
        for switch in self.query(".hook-switch Switch").results(Switch):
            switch.value = value

    def any_on(self) -> bool:
        """Whether a switch, as it stands, delegates through its hook."""
        return any(self._boxes().values())

    def _state_text(self) -> Text:
        """ON (a switch delegates) or OFF in words, and "press Save to apply"
        while the switches differ from the saved state (OMN-23413, operator
        2026-11-14). A state not read yet, or whose read failed, is said as
        such, never as OFF (review 2026-11-15)."""
        words = tui_design().delegation
        boxes = self._boxes()
        on = any(boxes.values())
        moved = boxes != self._saved_boxes()
        if not moved and self._saved in (None, "unknown"):
            reading = self._saved is None
            return Text(
                f"{words.glyph_unknown} "
                + (words.state_reading if reading else words.state_unread),
                style=_style("muted" if reading else "warning", "bold"),
            )
        parts: list[tuple[str, str]] = [
            (
                f"{words.glyph_on} {words.state_on}"
                if on
                else f"{words.glyph_off} {words.state_off}",
                _style("success" if on else "muted", "bold"),
            )
        ]
        if moved:
            parts.append(
                (
                    _say("state_pending_part", pending=words.state_pending),
                    _style("warning"),
                )
            )
        return Text.assemble(*parts)

    def _saved_boxes(self) -> dict[str, bool]:
        """Which hooks delegate, as status read them: none while delegation is
        off, and not a paused one."""
        return {
            hook.key: self._enabled and self._hooks.get(hook.key) != "paused"
            for hook in tui_design().delegation.hooks
        }

    def _boxes(self) -> dict[str, bool]:
        """Each hook's switch as it stands, or as composed when not drawn yet."""
        drawn = {
            switch.id: switch.value
            for switch in self.query(".hook-switch Switch").results(Switch)
        }
        saved = self._saved_boxes()
        return {key: drawn.get(f"use-{key}", saved[key]) for key in saved}

    def _hook_text(self, key: str) -> Text:
        """The hook line: its label, then whether Claude Code has the hook."""
        state = self._hooks.get(key)
        unread = (
            "hook_state_unread" if self._saved == "unknown" else "hook_state_unknown"
        )
        word, colour = {
            "installed": ("hook_state_installed", "success"),
            "missing": ("hook_state_missing", "warning"),
            "paused": ("hook_state_paused", "warning"),
        }.get(state or "", (unread, "muted"))
        return Text.assemble(
            (f"{_say('hook_label')}   ", _style("primary", "bold")),
            (_say(word), _style(colour)),
        )

    def _hook_problem(self, key: str) -> bool:
        """The hook's line shows only when something is wrong: delegation is
        on and Claude Code lacks the hook or has it paused (OMN-26688)."""
        return self._enabled and self._hooks.get(key) in ("missing", "paused")

    @_when_built
    def show_state(
        self, delegation: DelegationState | None, hooks: dict[str, str]
    ) -> None:
        """Redraw from status read again: after a Save, when the start-up read
        lands, after a palette command (OMN-23413, review 2026-11-15). A switch
        the user has not moved moves to the state read."""
        untouched = self._boxes() == self._saved_boxes()
        self._saved = delegation
        self._enabled = delegation == "hook"
        self._hooks = dict(hooks)
        if not list(self.query("#on-state")):  # not composed: compose draws it
            return
        for hook in tui_design().delegation.hooks:
            line = self.query_one(f"#hook-{hook.key}", Static)
            line.update(self._hook_text(hook.key))
            line.display = self._hook_problem(hook.key)
        if untouched:
            for key, value in self._saved_boxes().items():
                self.query_one(f"#use-{key}", Switch).value = value
        self.query_one("#on-state", Static).update(self._state_text())
        self._show_turn()

    def on_switch_changed(self, _event: Switch.Changed) -> None:
        self.query_one("#on-state", Static).update(self._state_text())
        self._show_turn()

    def _claude_look(self) -> tuple[bool | None, str]:
        """Claude Code's switch: on or off, or no side and a word while a
        switch runs or the state is not read."""
        if self._switching:
            return None, _say("toggle_switching")
        if self._saved is None:
            return None, _say("toggle_reading")
        if self._saved == "unknown":
            return None, _say("toggle_unread")
        on = self.any_on()
        return on, _say("toggle_on" if on else "toggle_off")

    def toggle_paint(self, on: bool | None) -> dict[str, str]:
        """A switch's colours in the open theme: a green knob and word on a
        dark green track when on; grey otherwise, its knob lighter than its
        word."""
        found = self.app.get_css_variables()
        theme = tui_design().theme

        def colour(name: str) -> str:
            return found.get(name) or str(getattr(theme, name.replace(DASH, "_")))

        # 2026-12-05 (more contrast): the tracks stand out from the page, so
        # the word and knob take whichever of the text colour, white or black
        # reads best on the track.
        track = colour("toggle-on" if on else "toggle-off")
        rule = tui_design().contrast
        ink = best_ink(track, colour("foreground"), rule.light, rule.dark)
        if on:
            return {"track": track, "knob": ink, "ink": ink}
        try:
            knob = Color.parse(ink).blend(Color.parse(track), rule.knob).hex
        except Exception:  # an ANSI colour has no shade to blend
            knob = colour("muted")
        return {"track": track, "knob": knob, "ink": ink}

    def _count_text(self) -> Text:
        """How many agents are switched on, of all listed."""
        agents = self._listed()
        on = int(self._claude_look()[0] is True) + sum(
            self._agents.get(agent.key, False) for agent in agents if not agent.live
        )
        return Text(
            _say("agents_enabled", on=on, total=len(agents)), style=_style("muted")
        )

    def _show_turn(self) -> None:
        """Claude Code's switch shows the state: knob right and green on, left
        and grey off, no knob while a switch runs or the state is not read."""
        # One line, its ends round where the terminal draws them (cli_toggle).
        switch = self.query_one("#dturn", ToggleSwitch)
        on, word = self._claude_look()
        moving = self._switching and self._motion is not None
        switch.draw(
            on,
            word,
            self.toggle_paint(on),
            phase=self._frame if moving else None,
            toward_on=self._toward_on,
        )
        switch.set_class(on is None, "-busy")
        switch.set_class(on is True, "-on")
        switch.set_class(on is False, "-off")
        components = self.query_one("#deleg-components", Static)
        plugin = self._hooks.get("plugin")
        # Operator reports 2026-12-06: a developer's plugin stays on while its
        # switch is off, so a plugin line there would contradict the switch;
        # the words beside the switch say it, as for a customer ("just write
        # plugin"). A customer's plugin is the switch: its line shows only
        # where it says something the switch does not.
        if self._hooks.get("profile") == PROFILE_DEVELOPER:
            components.display = False
            key = ""
        else:
            components.display = plugin in (STATE_ON, STATE_OFF) and (
                on is None or (plugin == STATE_ON) is not on
            )
            key = (
                "delegation_plugin_on"
                if plugin == STATE_ON
                else "delegation_plugin_off"
            )
        if components.display:
            components.update(Text(_say(key)))
        self._show_says(on, word)
        self._show_ready()
        self._show_agents()
        self.show_hint()
        self.call_after_refresh(self._fit_page)

    def _show_says(self, on: bool | None, word: str) -> None:
        """Beside the one switch: its state, and the key that changes it."""
        if not self.query("#dsays"):
            return
        colour = "foreground"
        if self._switching:
            head = _say("deleg_turning_on" if self.any_on() else "deleg_turning_off")
        elif on is None and self._saved == "unknown":
            head = _say("deleg_state_unread")  # screen review R1-06
        elif on is None:
            head = f"{_say('deleg_is_unread')} ({word})"
        else:
            head = _say("deleg_is_on" if on else "deleg_is_off")
            if self._done_moment:  # the switch landed: said with a tick
                head = f"{tui_design().glyphs.done} {head}"
                colour = "success"
        self.query_one("#dsays-head", Static).update(Text(head, _style(colour, "bold")))
        self._show_steps()
        about = self.query_one("#hooks-title", Static)
        about.display = (
            on is not None
            and not self._disagrees  # the restart line says it
            # One line for a developer and a customer (operator 2026-12-06).
            # Without Claude Code there is nothing to turn on: only how to get it.
            and (on or self._claude_state != "not_installed")
            and bool(models_that_can_run(self._selection.entries))
        )
        if on is not None:
            about.update(
                Text(
                    _say("delegation_about" if on else "delegation_off_tip"),
                    _style("muted"),
                )
            )

    def has_rows(self) -> bool:
        return False  # one panel, as tall as what it says

    def hint_key(self) -> str:
        if isinstance(self.focused, _PageLink):
            return f"hint_delegation_{str(self.focused.id).removeprefix('deleg-')}"
        state = STATE_ON if self._enabled else STATE_OFF
        if state == STATE_OFF and not models_that_can_run(self._selection.entries):
            state = "no_models"  # space has nothing to turn on (R1-05)
        return f"hint_delegation_{state}"

    def _show_agents(self) -> None:
        """Each agent in progress as switched, and the count."""
        paint = {True: self.toggle_paint(True), False: self.toggle_paint(False)}
        for agent in self._listed():
            if agent.live:
                continue
            on = self._agents.get(agent.key, False)
            word = _say("toggle_on" if on else "toggle_off")
            self.query_one(f"#agent-{agent.key}", ToggleSwitch).draw(
                on, word, paint[on]
            )
        self.query_one("#dcount", Static).update(self._count_text())

    def action_save(self) -> None:
        """Switch here and stay; the outcome shows on this tab."""
        if self._done_timer is not None:  # a last switch's steps go (R2-1)
            self._done_timer.stop()
            self._done_timer = None
        self._done_moment = False
        self._disagrees = False
        self._steps = None
        self._show_steps()
        if self.any_on() and not models_that_can_run(self._selection.entries):
            self._sync_switches()
            self._show_turn()
            self._note(tui_design().delegation.no_models, "info")
            return
        self._run(self._save)

    async def _save(self, app: OnexApp) -> Text | str | None:
        """Check Claude Code again, then run the switch's commands, or say why
        nothing was sent. Nothing is sent from a state nobody has read, and an
        untouched switch never sends off over a failed read (review 2026-11-15)."""
        words = tui_design().delegation
        boxes = self._boxes()
        on = any(boxes.values())  # both off is delegation off: the hooks go
        touched = boxes != self._saved_boxes()
        unread = self._saved not in (STATE_OFF, "hook")
        if on or unread:  # the tab may be minutes old: ask again, not the cache
            await self._check_claude()
        if self._saved is None:
            return Text(words.save_reading, style=_style("warning"))
        if unread and not touched:
            said = (
                words.save_unread if self._saved == "unknown" else words.save_just_read
            )
            return Text(said, style=_style("warning"))
        if on:
            self._selection = await app.load_selection()
            if not self._selection.complete or not models_that_can_run(
                self._selection.entries
            ):
                self._sync_switches()
                reason = (
                    words.no_models
                    if self._selection.complete
                    else _say("delegation_models_unread")
                )
                return Text(reason, style=_style("warning"))
        if on and self._claude_state == "not_installed":  # the user installs it
            line = str(self.query_one("#claude", Static).render())
            return Text(line, style=_style("warning"))
        self._step_to("run")
        result = await app.apply_delegation(
            ModelTuiDelegationChoice(
                on=on, commands=words.enable if on else words.disable
            )
        )
        # One hook, one switch (OMN-23413 Amendment 14a): on is the hook on.
        said = result.plain if isinstance(result, Text) else str(result or "")
        if said.endswith(_say("delegation_restart_on")) or said.endswith(
            _say("delegation_restart_off")
        ):
            self._disagrees = True  # A23 f3 item 2
            self._show_says(*self._claude_look())
        return result

    def action_cancel(self) -> None:
        self._close()
