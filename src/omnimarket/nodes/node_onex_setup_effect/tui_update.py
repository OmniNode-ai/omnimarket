# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The window /update of the onex TUI, and the update that it shows (OMN-26620 AC231 to
AC234).

The update belongs to the TUI and not to the window: "Work on" closes the window, one line
follows the update, and /update opens the window again. The new onex takes its place only
after the TUI has closed, so no page is ever read from another version than the one that
runs.
"""

from __future__ import annotations

import contextlib
import re
import threading
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Literal, NamedTuple, cast

from omnibase_core.errors.model_onex_error import ModelOnexError
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from omnimarket.handlers.cli_failure import say
from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.handlers.load_in_words import (
    arrived,
    size_of,
    time_left,
    time_of,
)
from omnimarket.handlers.update_record import chosen, keep
from omnimarket.models.onex_update import (
    EnumOnexUpdateStatus,
    ModelOnexUpdateRequest,
    ModelOnexUpdateStep,
)
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard import onex_root
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.tui_base import _LOG, _say
from omnimarket.nodes.node_onex_setup_effect.tui_tabs import KeysScreen

if TYPE_CHECKING:
    from omnimarket.models.model_onex_update_plan import ModelOnexUpdatePlan
    from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp
    from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
        HandlerOnexUpdate,
    )


def _bound(name: str) -> float:
    return float(
        packaged_contract_value(
            "omnimarket.nodes.node_onex_setup_effect", "tui_bounds", name
        )
    )


#: How long a question must have been on the screen before enter or a click answers it.
_READ_S = _bound("update_answer_seconds")
#: Below this speed a load that takes longer than a minute is called slow.
_SLOW = _bound("update_slow_bytes_a_second")
_BOX = 70

State = Literal[
    "looking",
    "newest",
    "ahead",
    "new",
    "running",
    "ready",
    "installed",
    "stopped",
    "trouble",
]


def _rest(plan: ModelOnexUpdatePlan | None) -> int:
    """The bytes that onex could load ahead for this version."""
    exact = plan.exact if plan else None
    return max(0, exact.size - plan.here) if plan and exact else 0


class QuietLoad:
    """Loads a new version while the person works, for those who allowed it (AC234). What
    goes wrong is only logged, for nobody asked for this load just now."""

    def __init__(
        self,
        make: Callable[[], HandlerOnexUpdate],
        tell: Callable[[str, bool], object],
    ) -> None:
        self._make = make
        #: Hears which version is newer, and whether it is loaded.
        self._tell = tell
        self._stop = threading.Event()
        threading.Thread(target=self._run, name="onex-load-ahead", daemon=True).start()

    def halt(self) -> None:
        """Stop. What has arrived stays for the next time."""
        self._stop.set()

    def _run(self) -> None:
        version, loaded = "", False
        try:
            updater = self._make()
            plan = updater.plan(ModelOnexUpdateRequest())
            if plan.status is EnumOnexUpdateStatus.UPDATE:
                version = plan.target
                # Another onex that comes first is said in the window, before any load (AC236).
                alone = updater.comes_first() is None
                if plan.exact and alone and not self._stop.is_set():
                    updater.load_ahead(plan, self._stop)
                    loaded = True
        except Exception as error:
            if not self._stop.is_set():
                _LOG.warning("no version was loaded ahead: %s", error, exc_info=True)
        if self._stop.is_set():
            return  # today's look is not done: the next start goes on
        keep(onex_root(), checked_at=time.time())
        if version:
            with contextlib.suppress(RuntimeError):  # onex is closing
                self._tell(version, loaded)


class UpdateJob:
    """One update, from the look at the package index to the switch. It works on a thread of
    its own, which can be waited for after the TUI has closed."""

    def __init__(
        self,
        make: Callable[[], HandlerOnexUpdate],
        installed: str,
        tell: Callable[[], object],
    ) -> None:
        self._make = make
        self._updater: HandlerOnexUpdate | None = None
        #: Has the TUI draw what changed. It is called from the update's own thread.
        self._tell = tell
        self._told = False
        self.installed = installed
        self.state: State = "looking"
        self.plan: ModelOnexUpdatePlan | None = None
        #: Says that another onex starts when onex is typed, or nothing.
        self.other = ""
        self.step: ModelOnexUpdateStep | None = None
        #: What the bar shows: it never goes back.
        self.percent = 0
        #: The second in which each of the four steps began.
        self.began: list[int] = []
        #: The bytes that are here, kept when the update ends early.
        self.there = 0
        self.note = ""
        self.said = ""
        #: The command that updates an onex which something else installed; None for all
        #: that can be tried again.
        self.command: str | None = None
        #: Where a task runs that a restart would end.
        self.task: Literal["", "here", "elsewhere"] = ""
        #: The person chose to restart as soon as no task runs.
        self.after_task = False
        #: "Switch now": all was loaded before, so it goes on to the restart unasked.
        self.at_once = False
        #: Whether onex may load new versions while the person works: asked as long as nobody
        #: chose, or just answered with yes.
        self.offer: Literal["", "asks", "yes"] = ""
        self._stop = threading.Event()
        self._go = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def runs(self) -> bool:
        """Whether the new onex is loaded or put together at this moment."""
        return self.state == "running"

    @property
    def stopping(self) -> bool:
        return self.runs and self._stop.is_set()

    def drawn(self) -> None:
        """The screen shows what is known now: the next change is told again."""
        self._told = False

    def _becomes(self, state: State) -> None:
        self.state = state
        self._changed()

    def _changed(self) -> None:
        if not self._told:
            self._told = True
            with contextlib.suppress(RuntimeError):  # onex is closing
                self._tell()

    def _start(self, work: Callable[[], None]) -> None:
        self._thread = threading.Thread(target=work, name="onex-update", daemon=True)
        self._thread.start()

    def look(self) -> None:
        """Read in the package index whether there is a newer onex."""
        self._becomes("looking")
        self._start(self._look)

    def _look(self) -> None:
        try:
            self._updater = self._updater or self._make()
            plan = self._updater.plan(ModelOnexUpdateRequest())
            self.plan = plan
            if plan.status is EnumOnexUpdateStatus.UPDATE:
                if first := self._updater.comes_first():
                    self.other = say(
                        "update_other_first", path=first, own=self._updater.launcher
                    )
                asks = _rest(plan) and chosen(onex_root()) is None
                self.offer = "asks" if asks else ""
                self._becomes("new")
                return
            newest = plan.status is EnumOnexUpdateStatus.CURRENT
            self._becomes("newest" if newest else "ahead")
            self._updater.remove_leftovers(loaded=True)
        except Exception as error:
            self._ended(error)

    def allow(self) -> bool:
        """The person lets onex load new versions while they work. False when their answer
        could not be kept."""
        if self.state != "new" or self.offer != "asks":
            return True
        if not keep(onex_root(), updates="load"):
            return False
        self.offer = "yes"
        self._changed()
        return True

    @property
    def leaves_a_load(self) -> bool:
        """Whether the person put off a version that onex may load meanwhile."""
        put_off = self.state == "new" and _rest(self.plan) > 0
        return put_off and chosen(onex_root()) == "load"

    def begin(self) -> None:
        """Load the new onex and put it together beside the installed one."""
        self._stop, self._go = threading.Event(), threading.Event()
        self.step, self.percent, self.began, self.note = None, 0, [], ""
        self._becomes("running")
        self._start(self._apply)

    def _apply(self) -> None:
        try:
            if self._updater is not None and self.plan is not None:
                self._updater.apply(
                    ModelOnexUpdateRequest(),
                    self.plan,
                    self._hear,
                    self._stop,
                    self._go,
                )
            self._becomes("installed")
        except Exception as error:
            self._ended(error)

    def _hear(self, step: ModelOnexUpdateStep) -> None:
        if step.ready and self.state == "ready":
            return  # it is said until onex restarts, and the time it took is over
        self.percent = max(self.percent, step.percent)
        self.note = step.note or self.note
        self.there = step.there or self.there
        while len(self.began) <= step.phase:  # one that was jumped over took no time
            self.began.append(step.seconds)
        self.step = step
        if step.ready and self.state == "running":
            self.state = "ready"
        self._changed()

    def _ended(self, error: Exception) -> None:
        """The update, or the look, ended without a new onex."""
        self.command = None
        if isinstance(error, ModelOnexError):
            self.said = error.message
            self.command = getattr(error, "command", None)
        else:  # nobody foresaw it: the log has all of it
            _LOG.error("the update ended", exc_info=error)
            self.said = _say("update_unknown", version=self.installed)
        self._becomes("stopped" if self._stop.is_set() else "trouble")

    def halt(self) -> None:
        """Stop the load. The thread says when it has ended."""
        self._stop.set()
        self._changed()

    def look_for_tasks(self, *, here: bool) -> None:
        """Whether a task runs that a restart would end."""
        ready = self.state == "ready" and self._updater is not None
        if here:
            self.task = "here"
        else:
            other = ready and self._updater is not None and self._updater.task_runs()
            self.task = "elsewhere" if other else ""

    def finish(self, patience: float) -> str:
        """What is left to do now that the TUI has closed, and the line that says what
        came of it. A new onex that is ready takes its place, unless a task of another
        window keeps the old one for longer than ``patience`` seconds."""
        thread = self._thread
        if thread is None or self.state not in ("running", "ready", "trouble"):
            return ""
        if self.state == "ready" and not self._stop.is_set():
            self.look_for_tasks(here=False)
            self._go.set()
            end = time.monotonic() + (0 if self.task else patience)
            while thread.is_alive() and (self._takes_place() or time.monotonic() < end):
                thread.join(0.05)
            if self._is_installed():
                return _say("update_installed", version=self.target)
            if self.state == "ready":
                self._leave(thread, patience)
                return _say("update_task_keeps", installed=self.installed)
            return self.said
        self._leave(thread, patience)
        return " ".join(part for part in (self.said, kept(self)) if part)

    def _is_installed(self) -> bool:
        """Its own thread says so."""
        return self.state == "installed"

    def _takes_place(self) -> bool:
        """The switch itself has begun, which nothing may end in the middle."""
        return self.step is not None and self.step.percent > 98

    def _leave(self, thread: threading.Thread, patience: float) -> None:
        self._stop.set()
        thread.join(patience)

    @property
    def target(self) -> str:
        return self.plan.target if self.plan else ""


class Line(NamedTuple):
    text: Text
    #: 0 stays in every window. The higher, the sooner a line goes where there is no room.
    spare: int = 0


class View(NamedTuple):
    """What the window shows of an update."""

    role: Literal["goes", "good", "asks"]
    lines: Sequence[Line]
    buttons: tuple[str, ...] = ()
    keys: str = ""
    state: State = "looking"


#: Blank rows go first, then what is said besides.
_BLANK = Line(Text(), 9)


def _clock(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"


def _muted(name: str, spare: int = 0, **parts: object) -> Line:
    return Line(Text(_say(name, **parts), style=_style("muted")), spare)


def _row(left: Text, right: str, width: int, role: str = "muted") -> list[Line]:
    """Words, and what belongs to them at the right edge, or below them where the window is
    too narrow for both."""
    beside = Text(right, style=_style(role))
    gap = width - cell_len(left.plain) - cell_len(right)
    if not right:
        return [Line(left)]
    if gap < 2:
        return [Line(left), Line(beside, 6)]
    return [Line(Text.assemble(left, " " * gap, beside))]


def _said(glyph: str, role: str, words: str, *extra: str) -> Text:
    return Text.assemble((glyph, _style(role)), "  ", (words, " ".join(extra)))


def _done(name: str, **parts: object) -> Text:
    return _said(tui_design().glyphs.done, "success", _say(name, **parts))


def _released(when: datetime | None) -> str:
    if when is None:
        return ""
    day = when.astimezone()
    days = (datetime.now().astimezone().date() - day.date()).days
    if days <= 0:
        return _say("update_released_today")
    if days == 1:
        return _say("update_released_yesterday")
    return _say("update_released_on", day=f"{day:%b} {day.day}")


def _versions(plan: ModelOnexUpdatePlan) -> Text:
    return Text.assemble(
        (_say("update_onex", version=plan.installed), _style("muted")),
        (f"  {tui_design().drawing.flow_arrow}  ", _style("primary")),
        (plan.target, _style("primary", "bold")),
    )


def _new(job: UpdateJob, plan: ModelOnexUpdatePlan, width: int) -> View:
    lines = _row(_versions(plan), _released(plan.released), width)
    exact = plan.exact
    if exact is not None and exact.news:
        lines += [_BLANK, Line(Text(_say("update_news"), style="bold"), 5)]
        lines += [Line(Text(_say("update_news_line", line=x)), 5) for x in exact.news]
    lines.append(_BLANK)
    loaded = exact is not None and plan.here >= exact.size
    if loaded:
        lines.append(Line(_done("update_all_here")))
    elif exact is not None:
        size = Text(_say("update_size", size=size_of(exact.size - plan.here)))
        if plan.takes is not None:
            size.append(tui_design().drawing.wide_separator, _style("muted"))
            size.append(
                _say("update_takes", time=time_of(plan.takes)), style=_style("muted")
            )
        lines.append(Line(size))
        if plan.here:
            lines.append(_muted("update_here", 3, size=size_of(plan.here)))
    lines.append(_muted("update_stays", 4))
    if job.other:
        lines += [_BLANK, Line(Text(job.other, style=_style("warning")))]
    if job.offer == "asks":
        lines += [_BLANK, _muted("update_ask_ahead", 7)]
    elif job.offer == "yes":
        lines += [_BLANK, Line(_done("update_ahead_on"), 7)]
    first = "switch" if loaded else "begin"
    return View("goes", lines, (first, "later"), _say("update_keys_new"))


def _steps(job: UpdateJob, plan: ModelOnexUpdatePlan, width: int) -> list[Line]:
    """The four steps: done with the time it took, now with where it stands, and to come."""
    glyphs, step = tui_design().glyphs, job.step
    now = step.phase if step else 0
    names = (
        _say("update_phase_list" if plan.exact else "update_phase_index"),
        _say("update_phase_load"),
        _say("update_phase_check"),
        _say("update_phase_switch", version=plan.target),
    )
    lines: list[Line] = []
    for number, name in enumerate(names):
        if number < now:
            took = job.began[number + 1] - job.began[number]
            lines += _row(_said(glyphs.done, "success", name), _clock(took), width)
        elif number > now or step is None:
            waits = _said(glyphs.dot_off, "muted", name, _style("muted"))
            lines.append(Line(waits))
        else:
            left = _said(glyphs.dot_on, "primary", name)
            lines += _row(left, _stands(job, step), width, "primary")
    return lines


def _stands(job: UpdateJob, step: ModelOnexUpdateStep) -> str:
    """How far the step is that runs now."""
    if step.everything:
        if not step.speed:  # not known yet, or nothing arrives: a line below says so
            return arrived(step)
        speed = _say("update_speed", size=size_of(step.speed))
        return arrived(step) + tui_design().drawing.wide_separator + speed
    if step.phase == 1:  # uv loads the packages, and says itself what it does
        return step.line
    return _clock(step.seconds - job.began[-1])


def _left(job: UpdateJob) -> str:
    """How long it still takes, where that is known."""
    step = job.step
    if step is None or job.plan is None or job.plan.exact is None or step.phase < 1:
        return ""
    if step.phase > 1:
        return _say("update_left_soon")
    return "" if step.left is None else time_left(step.left)


def _bar(percent: int, right: str, width: int) -> Text:
    """The words beside the bar keep their room, so it does not jump with each of them."""
    room = max(cell_len(right), cell_len(_say("update_left_soon")) + 2) if right else 0
    cells = max(1, width - 6 - (room + 3 if room else 0))
    full = cells * percent // 100
    cell = tui_design().drawing.bar_full
    return Text.assemble(
        (cell * full, _style("primary")),
        (cell * (cells - full), _style("border")),
        (f"{percent:>5}%", _style("primary", "bold")),
        (f"   {right}" if right else "", _style("muted")),
    )


def _running(job: UpdateJob, plan: ModelOnexUpdatePlan, width: int) -> View:
    step = job.step
    lines = [Line(_versions(plan), 2), _BLANK, *_steps(job, plan, width), _BLANK]
    lines += [Line(_bar(job.percent, _left(job), width)), _BLANK]
    keeps = _muted("update_keeps", 3, version=plan.installed)
    speed = step.speed if step else None
    if job.stopping:
        return View("goes", [*lines, _muted("update_stopping")])
    if speed == 0:
        lines += [Line(Text(_say("update_still"), style=_style("info")), 1), keeps]
    elif job.note:
        why, _, rest = job.note.partition("\n")
        lines.append(Line(Text(why, style=_style("info")), 1))
        lines.append(Line(Text(rest, style=_style("muted")), 3))
    elif step and speed is not None and speed < _SLOW and (step.left or 0) > 60:
        slow = _say("update_slow", size=size_of(speed))
        lines.append(Line(Text(slow, style=_style("info")), 1))
        lines += [_muted("update_work_on", 3), keeps]
    else:
        lines.append(keeps)
    return View("goes", lines, ("hide", "stop"), _say("update_keys_running"))


def _ready(job: UpdateJob, plan: ModelOnexUpdatePlan, width: int) -> View:
    took = _say("update_took", time=job.step.time) if job.step else ""
    lines = _row(_done("update_ready", version=plan.target), took, width)
    busy = {"here": "update_task_here", "elsewhere": "update_task_elsewhere"}
    said = Text(_say(busy.get(job.task, "update_restart")))
    keys = "update_keys_wait" if job.task else "update_keys_ready"
    buttons = ("wait" if job.task else "restart", "later")
    return View("good", [*lines, _BLANK, Line(said)], buttons, _say(keys))


def kept(job: UpdateJob) -> str:
    """What a stopped update leaves here for the next one."""
    exact = job.plan.exact if job.plan else None
    if exact is None or not job.there or job.state != "stopped":
        return ""
    return _say("update_kept", size=size_of(job.there))


def _trouble(job: UpdateJob) -> View:
    """The first sentence says what happened, the others what it means and what to do."""
    command = job.command
    if command:
        lines = [
            Line(Text(job.said.removesuffix(command).rstrip())),
            _BLANK,
            Line(Text(command, style=_style("primary"))),
        ]
        return View("asks", lines, ("copy", "close"), _say("update_keys_copy"))
    first, *others = re.split(r"(?<=[.?!])\s+", job.said, maxsplit=1)
    lines = [Line(Text(first)), _BLANK]
    lines += [
        Line(Text(said, style=_style("muted"))) for said in (*others, kept(job)) if said
    ]
    if command is not None:
        return View("asks", lines, ("close",), _say("update_keys_close"))
    return View("asks", lines, ("again", "close"), _say("update_keys_again"))


def view_of(job: UpdateJob, width: int) -> View:
    """The state is read once: the update's own thread can end it at any moment."""
    state = job.state
    return _view(job, state, width)._replace(state=state)


def _view(job: UpdateJob, state: State, width: int) -> View:
    plan, installed = job.plan, job.installed
    if state in ("stopped", "trouble"):
        return _trouble(job)
    if plan is None or state == "looking":
        lines = [
            Line(Text(_say("update_looking"))),
            _muted("update_this_is", version=installed),
        ]
        return View("goes", lines, (), _say("update_keys_looking"))
    if state == "new":
        return _new(job, plan, width)
    if state == "running":
        return _running(job, plan, width)
    if state in ("ready", "installed"):
        return _ready(job, plan, width)
    if state == "newest":
        said = _done("update_newest", version=plan.installed)
    else:
        said = _done("update_ahead", installed=plan.installed, target=plan.target)
    lines = [Line(said), _muted("update_looked", 1)]
    return View("good", lines, ("close",), _say("update_keys_close"))


def line_of(job: UpdateJob, width: int) -> Text | None:
    """The one line that follows an update whose window is closed."""
    glyphs, plan = tui_design().glyphs, job.plan
    if plan is None:
        return None
    muted = _style("muted")
    if job.state == "running":
        parts = [
            Line(
                _said(
                    glyphs.dot_on,
                    "primary",
                    _say("update_line_running", version=plan.target),
                )
            ),
            Line(Text(f"{job.percent}%", style=_style("primary", "bold")), 1),
            Line(Text(_left(job), style=muted), 2),
            _muted("update_line_shows"),
        ]
    elif job.state == "ready":
        parts = [Line(_done("update_line_ready", version=plan.target))]
        if job.after_task:
            parts.append(_muted("update_line_waits"))
        else:
            parts += [_muted("update_line_next", 1), _muted("update_line_restarts")]
    elif job.state in ("stopped", "trouble"):
        words = _say("update_line_trouble")
        parts = [
            Line(_said(glyphs.warning, "warning", words)),
            _muted("update_line_why"),
        ]
    else:
        return None
    parts = [part for part in parts if part.text.plain]
    between = tui_design().drawing.wide_separator

    def wide() -> int:
        return sum(cell_len(part.text.plain + between) for part in parts)

    while wide() - cell_len(between) > width and any(part.spare for part in parts):
        most = max(part.spare for part in parts)
        parts = [part for part in parts if part.spare != most]
    return Text(between, style=muted).join(part.text for part in parts)


def fitting(lines: Sequence[Line], rows: int, width: int, console: Console) -> Text:
    """The lines as they stand in the window, without what it has no room for."""
    shown = [(line.spare, line.text.wrap(console, width)) for line in lines]
    while sum(len(text) for _, text in shown) > rows:
        most = max(spare for spare, _ in shown)
        if not most:
            break
        shown = [(spare, text) for spare, text in shown if spare != most]
    return Text("\n").join(row for _, text in shown for row in text)


class UpdateWindow(ModalScreen[str]):
    """The window in the centre that does the whole update (AC232). It ends with what the
    person wants next: "restart", "hide" while the update goes on, or nothing."""

    CSS = f"""
    UpdateWindow {{ align: center middle; background: $background 55%; }}
    UpdateWindow #u-box {{ width: {_BOX}; max-width: 100%; height: auto; max-height: 100%; border: round $primary; border-title-style: bold; border-title-color: $primary; border-subtitle-color: $text-muted; border-subtitle-align: center; padding: 1 3; background: $background; }}
    UpdateWindow #u-box.-good {{ border: round $success; border-title-color: $success; }}
    UpdateWindow #u-box.-asks {{ border: round $warning; border-title-color: $warning; }}
    UpdateWindow #u-box.-plain {{ width: 100%; border: none; padding: 0 1; }}
    UpdateWindow #u-body {{ height: auto; }}
    UpdateWindow #u-buttons {{ height: 1; margin-top: 1; }}
    UpdateWindow #u-buttons Button {{ height: 1; min-width: 1; width: auto; padding: 0; border: none; margin: 0 2 0 0; }}
    """
    BINDINGS = [
        Binding("escape", "leave", show=False),
        Binding("w", "hide", show=False),
        Binding("b", "allow", show=False),
        Binding("right", "app.focus_next", show=False),
        Binding("left", "app.focus_previous", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def __init__(self, job: UpdateJob) -> None:
        super().__init__()
        self._job = job
        self._shown: tuple[State | None, tuple[str, ...]] = (None, ())
        self._since = 0.0

    def compose(self) -> ComposeResult:
        with Vertical(id="u-box"):
            yield Static(id="u-body")
            with Horizontal(id="u-buttons"):
                yield Button(id="u-first")
                yield Button(id="u-second")

    def on_mount(self) -> None:
        self.query_one("#u-box").border_title = f" {_say('update_title')} "
        self.draw()

    def on_resize(self) -> None:
        self.draw()

    def action_keys(self) -> None:
        # ? works in every window, dialogs too (A23 f4, item 1).
        self.app.push_screen(KeysScreen(page="update"))

    def draw(self) -> None:
        """Show where the update stands now."""
        if len(self.query("#u-body, #u-second")) < 2:
            return  # it opens or closes
        width, height = self.app.size
        welcome = tui_design().welcome
        plain = width < welcome.logo_min_width or height < welcome.logo_min_height
        inside = width - 2 if plain else min(_BOX, width) - 8
        view = view_of(self._job, inside)
        box = self.query_one("#u-box")
        box.set_class(plain, "-plain")
        box.set_class(view.role == "good", "-good")
        box.set_class(view.role == "asks", "-asks")
        box.border_subtitle = f" {view.keys} " if view.keys else ""
        around = (0 if plain else 4) + (2 if view.buttons else 0)
        self.query_one("#u-body", Static).update(
            fitting(view.lines, height - around, inside, self.app.console)
        )
        self._offer(view.state, view.buttons)

    def _offer(self, state: State, buttons: tuple[str, ...]) -> None:
        shown, before = self._shown
        self._shown = (state, buttons)
        if shown is not None and buttons == before:
            return
        self._since = time.monotonic()
        self.query_one("#u-buttons").display = bool(buttons)
        both = self.query("#u-buttons Button").results(Button)
        for number, button in enumerate(both):
            button.display = number < len(buttons)
            if button.display:
                button.label = f"  {_say(f'update_button_{buttons[number]}')}  "
                button.refresh(layout=True)  # it keeps the width of the words before
        if buttons and shown != state:
            self.query_one("#u-first").focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if time.monotonic() - self._since < _READ_S:
            return  # it was meant for what stood here before
        chosen = self._shown[1][event.button.id == "u-second"]
        does: dict[str, Callable[[], object]] = {
            "begin": self._job.begin,
            "switch": self._switch,
            "hide": self.action_hide,
            "stop": self._job.halt,
            "wait": self._wait,
            "restart": partial(self.dismiss, "restart"),
            "again": self._again,
            "copy": self._copy,
        }
        does.get(chosen, self.action_leave)()

    def _switch(self) -> None:
        self._job.at_once = True
        self._job.begin()

    def _wait(self) -> None:
        self._job.after_task = True
        self.dismiss("hide")

    def _again(self) -> None:
        if self._job.plan is None:
            self._job.look()
        else:
            self._job.begin()

    def _copy(self) -> None:
        self.app.copy_to_clipboard(self._job.command or "")

    def action_hide(self) -> None:
        if self._job.state == "running" and not self._job.stopping:
            self._job.at_once = False
            self.dismiss("hide")

    def action_allow(self) -> None:
        """New versions may be loaded while the person works (AC234)."""
        if time.monotonic() - self._since >= _READ_S and not self._job.allow():
            onex: OnexApp = cast("OnexApp", self.app)
            onex.toast(_say("settings_updates_unsaved"), "error")

    def action_leave(self) -> None:
        """Esc stops an update that runs, and closes the window else."""
        if self._job.state == "running":
            self._job.halt()
        else:
            self._job.after_task = False
            self.dismiss("")
