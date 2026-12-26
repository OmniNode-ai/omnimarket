# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The welcome's motion (OMN-26620, operator request 2026-12-06, E5).

One interval timer advances the welcome's frame: the dot travels the flow from
Your task through onex and along the branch to an outcome (cli_welcome_cards
draws it at each frame), the arrows between the setup cards light in turn, and
the next step not done pulses its border. A frame only recolours what
cli_welcome_cards draws: no character moves and no part changes size.

The timer runs only while Settings' Motion switch is on and the welcome's
guide shows. A frame is skipped while the input has text or another page is
open; the timer stops when the welcome is hidden or has moved for long enough
(AC200), and with Motion off none runs at all, so the welcome stays as
cli_welcome_cards draws it at rest.
"""

from __future__ import annotations

from collections.abc import Callable
from time import monotonic
from typing import TYPE_CHECKING, Any, Protocol, cast

from rich.style import Style
from textual.containers import Vertical
from textual.widgets import Button, Input

from omnimarket.nodes.node_onex_setup_effect.cli_feedback import NotificationStore
from omnimarket.nodes.node_onex_setup_effect.cli_shell import (
    SettingRow,
    say,
    set_button_words,
)
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import (
    STATE_OFF,
    STATE_ON,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style
from omnimarket.nodes.node_onex_setup_effect.cli_welcome_cards import (
    GUIDE_ROWS,
    step_done,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

if TYPE_CHECKING:
    from rich.text import Text
    from textual.app import App, ComposeResult
    from textual.screen import Screen
    from textual.timer import Timer
    from textual.widget import Widget

    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_status import (
        ModelTuiStatus,
    )

#: The welcome's parts that move, by widget id, and the first card line in
#: each: the roomy guide, and the small terminal's block under its rule line.
MOVING_PARTS = {"guide-wrap": "guide", "guide-compact": "guide-compact"}
FIRST_CARD_LINE = {"guide": 0, "guide-compact": 1}
PROMPT = "#prompt"
#: Frames each setup arrow stays lit, and each half of the next step's pulse.
ARROW_FRAMES = 3
PULSE_FRAMES = 4
#: Rows of one card's box, and the boxes side by side in each form.
BOX_ROWS = 4
PER_ROW = {"row": 4, "grid": 2}
NEWLINE = "\n"
DIM = Style(dim=True)


def _shown(part: Widget, main: Screen[Any]) -> bool:
    """``part`` and each of its containers up to ``main`` are displayed."""
    for node in part.ancestors_with_self:
        if node is main:
            return True
        if not node.display:
            return False
    return False


def _nth(line: str, char: str, index: int, start: int = 0) -> int:
    """Where the ``index``-th ``char`` from ``start`` is in ``line``; -1: none."""
    at = start - 1
    for _ in range(index + 1):
        at = line.find(char, at + 1)
        if at < 0:
            return -1
    return at


def _next_step(status: ModelTuiStatus) -> int | None:
    """The card of the first step not done yet; None once each is done. Only
    the state cli_welcome_cards shows is read: a step with none never pulses."""
    done = step_done(status)
    for index, step in enumerate(tui_design().welcome.guide.steps):
        if done.get(step.id) is False:
            return index
    return None


def _dress_cards(
    text: Text, first: int, form: str, waiting: int | None, frame: int
) -> Text:
    """``text`` with one setup arrow lit and, on the pulse's dim half, the
    waiting card's border dimmed. Only styles change."""
    drawing = tui_design().drawing
    tl, tr, bl, br, _, down = list(drawing.box_round)
    out = text.copy()
    lines = out.plain.split(NEWLINE)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)
    card_lines = range(first, min(first + GUIDE_ROWS[form], len(lines)))
    arrows = [
        starts[y] + x
        for y in card_lines
        for x, char in enumerate(lines[y])
        if char == drawing.flow_arrow
    ]
    if arrows:
        lit = arrows[(frame // ARROW_FRAMES) % len(arrows)]
        out.stylize(style("primary", "bold"), lit, lit + 1)
    if waiting is None or (frame // PULSE_FRAMES) % 2 == 0:
        return out
    top = first + BOX_ROWS * (waiting // PER_ROW[form])
    if top + BOX_ROWS > len(lines):
        return out
    side = waiting % PER_ROW[form]
    for y, (left, right) in zip(
        range(top, top + BOX_ROWS),
        ((tl, tr), (down, down), (down, down), (bl, br)),
        strict=True,
    ):
        line = lines[y]
        if left == down:
            begin = _nth(line, down, 2 * side)
            end = _nth(line, down, 0, begin + 1)
            spans = [(begin, begin + 1), (end, end + 1)]
        else:
            begin = _nth(line, left, side)
            end = _nth(line, right, 0, begin + 1)
            spans = [(begin, end + 1)]
        if begin < 0 or end < 0:
            return text.copy()
        for start, stop in spans:
            out.stylize(DIM, starts[y] + start, starts[y] + stop)
    return out


class WelcomeMotion:
    """The welcome's animation timer and Settings' Motion switch behind it."""

    def __init__(self, app: App[Any], *, redraw: Callable[[], None]) -> None:
        #: ``redraw`` draws the welcome's parts at the current frame.
        self._app = app
        self._redraw = redraw
        self.on = NotificationStore.load_motion()
        #: The frame drawn; 0 is the welcome at rest.
        self.frame = 0
        self._timer: Timer | None = None
        self.clock = monotonic
        #: AC200: how long it may still move, and when it last ticked.
        self._left = tui_design().welcome.diagram.pulse_for_seconds
        self._ticked = 0.0

    @property
    def running(self) -> bool:
        """Whether the timer runs: the welcome is drawn moving."""
        return self._timer is not None

    def _main(self) -> Screen[Any] | None:
        stack = self._app.screen_stack
        return stack[0] if stack else None

    def showing(self) -> bool:
        """Whether a moving part of the welcome is on the main screen."""
        main = self._main()
        if main is None:
            return False
        return any(
            _shown(part, main)
            for name in MOVING_PARTS
            for part in main.query(f"#{name}")
        )

    def paused(self) -> bool:
        """Text is being typed, or another page is open over the welcome."""
        main = self._main()
        if main is None or self._app.screen is not main:
            return True
        prompts = main.query(PROMPT)
        return bool(prompts) and bool(prompts.first(Input).value)

    def sync(self) -> None:
        """Start the timer when the welcome shows with Motion on; else stop it.
        Once it has moved for long enough, no new layout starts it again."""
        diagram = tui_design().welcome.diagram
        wanted = self.on and diagram.pulse and self._left > 0 and self.showing()
        if wanted and self._timer is None:
            self._ticked = self.clock()
            self._timer = self._app.set_interval(diagram.pulse_seconds, self.advance)
            self._redraw()
        elif not wanted and self._timer is not None:
            self.stop()

    def stop(self) -> None:
        """Stop the timer and draw the welcome at rest; free while stopped."""
        if self._timer is None:
            return
        self._timer.stop()
        self._timer = None
        self.frame = 0
        if self._app.screen_stack:
            self._redraw()

    def advance(self) -> None:
        """The timer's tick: one frame on, unless paused. Hidden stops it, and so
        does the end of its time, which a pause does not use up: it is counted
        by the clock, as a slow computer draws fewer frames in it."""
        if self._timer is None:
            return
        now = self.clock()
        passed, self._ticked = now - self._ticked, now
        if not self.showing():
            self.stop()
        elif not self.paused():
            self._left -= passed
            if self._left <= 0:
                self.stop()
            else:
                self.frame += 1
                self._redraw()

    def dress(
        self, parts: dict[str, Text], status: ModelTuiStatus, form: str | None
    ) -> dict[str, Text]:
        """The welcome's parts at this frame: unchanged while stopped."""
        if self._timer is None or form not in PER_ROW:
            return parts
        waiting = _next_step(status)
        dressed = dict(parts)
        for key, first in FIRST_CARD_LINE.items():
            if key in parts:
                dressed[key] = _dress_cards(
                    parts[key], first, form, waiting, self.frame
                )
        return dressed

    def set_on(self, on: bool) -> bool:
        """Settings' Motion switch: saved beside the other switches, then
        applied; False when it could not be saved (nothing changes)."""
        if not NotificationStore.save_motion(on):
            return False
        self.on = on
        self._left = tui_design().welcome.diagram.pulse_for_seconds
        self.sync()
        return True


class _MotionApp(Protocol):
    welcome_motion: WelcomeMotion

    def toast(self, words: str, kind: str) -> None: ...


class MotionSwitch(Vertical):
    """Settings' Motion row: its state and the button that turns it over."""

    DEFAULT_CSS = """
    MotionSwitch { height: auto; }
    MotionSwitch #smotion { margin-top: 1; }
    """

    def compose(self) -> ComposeResult:
        yield SettingRow(id="smotion", classes="srow")
        yield Button("", id="settings-motion")

    def on_mount(self) -> None:
        self.show()

    def _app(self) -> _MotionApp:
        return cast("_MotionApp", self.app)

    def show(self) -> None:
        on = self._app().welcome_motion.on
        state = say(f"settings_notifications_{STATE_ON if on else STATE_OFF}")
        self.query_one("#smotion", SettingRow).update(
            say("settings_motion", state=state)
        )
        set_button_words(
            self.query_one("#settings-motion", Button),
            say(f"settings_motion_turn_{STATE_OFF if on else STATE_ON}"),
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id != "settings-motion":
            return
        event.stop()
        app = self._app()
        if app.welcome_motion.set_on(not app.welcome_motion.on):
            self.show()
        else:
            app.toast(say("settings_notifications_unsaved"), "error")


__all__ = ["MotionSwitch", "WelcomeMotion"]
