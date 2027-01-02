# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# Textual has no public way to limit or take down a toast: its own collection of
# notifications is read and written here, in ``ToastApp``, and nowhere else.
"""How the app says what an action came to (OMN-26620 AC27, AC28).

Toasts, the spinner and job chip of a slow action, and the desktop
notification written to the terminal. Times and glyphs are passed in, from
``tui_design.yaml``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from rich.cells import cell_len
from textual.app import App
from textual.content import Content
from textual.notifications import Notification, SeverityLevel
from textual.screen import Screen
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Static
from textual.widgets._toast import Toast, ToastRack

from omnimarket.nodes.node_onex_setup_effect.cli_shell import HintLine
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

#: Ends words that were cut.
_CUT = tui_design().drawing.ellipsis

if TYPE_CHECKING:
    from omnimarket.handlers.model_removal_undo import ModelRemovalSnapshot

_LOG = logging.getLogger(__name__)

#: A toast's kind and the severity Textual draws it with.
_SEVERITY: Mapping[str, SeverityLevel] = {
    "success": "information",
    "info": "information",
    "warning": "warning",
    "error": "error",
}
#: An error stays until Esc: far longer than any session.
_UNTIL_ESC = 365 * 24 * 3600.0


#: The id Textual gives the holder of a toast, ahead of the notification's id.
_HOLDER_PREFIX = "--textual-toast-"


class ToastApp(App[int]):
    """An app whose own toasts can be asked about, put up and taken down.

    Textual keeps them in private members of ``App``; a subclass reaches them
    through ``self``, so the one place that does is this class."""

    def holds_toast(self, note: Notification) -> bool:
        return note in self._notifications

    def put_up_toast(self, note: Notification) -> None:
        self._notifications.add(note)
        self._refresh_notifications()

    def take_down_toast(self, note: Notification, *, refresh: bool) -> None:
        self._unnotify(note, refresh=refresh)

    def redraw_toasts(self) -> None:
        self._refresh_notifications()


def _toast_identity(toast: Toast) -> str | None:
    """The identity of the notification a drawn toast shows: its holder's id."""
    holder_id = toast.parent.id if toast.parent is not None else None
    if holder_id is None or not holder_id.startswith(_HOLDER_PREFIX):
        return None
    return holder_id.removeprefix(_HOLDER_PREFIX)


class ToastStack:
    """At most ``most`` toasts; a new one pushes out the oldest that is not an
    error. Errors are never pushed out: with only errors shown, what comes next
    waits for one to be cleared."""

    def __init__(
        self,
        app: ToastApp,
        *,
        most: int,
        seconds: Mapping[str, float],
        glyphs: Mapping[str, str],
        strip: Sequence[str],
    ) -> None:
        self._app = app
        self._most = most
        self._seconds = seconds
        self._glyphs = glyphs
        self._strip = tuple(strip)
        self._kinds: dict[str, str] = {}
        self._shown: list[Notification] = []
        self._waiting: list[tuple[Notification, str]] = []

    def add(
        self,
        words: str,
        kind: str,
        *,
        title: str = "",
        seconds: float | None = None,
        markup: bool = False,
    ) -> None:
        for glyph in (*self._strip, self._glyphs[kind]):
            words = words.removeprefix(f"{glyph} ")
        words = self._short(words)
        if seconds is None:
            seconds = self._seconds.get(kind, _UNTIL_ESC)
        note = Notification(
            f"{self._glyphs[kind]} {words}",
            title,
            _SEVERITY[kind],
            seconds,
            markup=markup,
        )
        self._kinds[note.identity] = kind
        self._show(note, kind)

    def _live(self) -> list[Notification]:
        """What is on the screen: a message that was taken down is no longer held."""
        self._shown = [
            n for n in self._shown if self._app.holds_toast(n) and not n.has_expired
        ]
        return self._shown

    def _show(self, note: Notification, kind: str) -> None:
        shown = self._live()
        if len(shown) >= self._most:
            oldest = next(
                (n for n in shown if self._kinds.get(n.identity) != "error"), None
            )
            if oldest is None:
                self._waiting.append((note, kind))
                return
            self._app.take_down_toast(oldest, refresh=False)
        shown.append(note)
        self._app.put_up_toast(note)

    def _short(self, words: str) -> str:
        """At most two lines of the toast's width, an ellipsis where it is cut."""
        line = max(min(60, self._app.size.width // 2) - 6, 12)
        room = 2 * line - 3
        if len(words) <= room:
            return words
        return words[: room - 1].rstrip() + _CUT

    def _seat(self) -> None:
        """Seat the rack bottom right, just above the hint line or the prompt box."""
        screen = self._app.screen
        foot = next(iter(screen.query("#hint")), None) or next(
            iter(screen.query("#promptrow")), None
        )
        racks = screen.query(ToastRack)
        if foot is not None and racks:
            above = max(screen.size.height - foot.region.y, 1)
            racks.first().styles.margin = (0, 0, above, 0)

    def mark(self, tries: int = 20) -> None:
        """Give each drawn toast the classes that say what it is. Textual mounts
        a toast some refreshes after it is raised, so look again until it has."""
        self._seat()
        marked = set()
        for toast in self._app.screen.query(Toast):
            identity = _toast_identity(toast)
            kind = self._kinds.get(identity) if identity is not None else None
            if identity is not None and kind:
                toast.add_class("dp-toast", f"-{kind}")
                marked.add(identity)
        if tries and any(n.identity not in marked for n in self._live()):
            self._app.call_after_refresh(self.mark, tries - 1)

    def release(self) -> None:
        """Show what waited for room."""
        while self._waiting and len(self._live()) < self._most:
            note, kind = self._waiting.pop(0)
            note.raised_at = Notification(note.message).raised_at
            self._show(note, kind)

    def forget(self) -> None:
        self._shown.clear()
        self._waiting.clear()

    def dismiss_errors(self) -> bool:
        """Esc: clear the errors on screen. False when there was none, or when the screen
        on top does not draw them: they are there again after it."""
        if self._app.screen.query("YesNoScreen Toast"):
            return False
        errors = [n for n in self._live() if self._kinds.get(n.identity) == "error"]
        for note in errors:
            self._app.take_down_toast(note, refresh=False)
        if errors:
            self._app.redraw_toasts()
            self.release()
        return bool(errors)


@dataclass
class _Chip:
    """A screen's one job chip, shared by its jobs; the latest one names it."""

    jobs: list[SlowJob] = field(default_factory=list)
    widget: Static | None = None
    line: Widget | None = None


_CHIPS: WeakKeyDictionary[Screen[Any], _Chip] = WeakKeyDictionary()


class SlowJob:
    """A job over ``after`` seconds: a spinner where it happens and a chip at
    the right of the bottom line, until :meth:`stop`. With ``chip=False`` the
    spinner alone shows it, for a job whose spot already says what it waits on."""

    def __init__(
        self,
        screen: Screen[Any],
        label: str,
        *,
        spot: Callable[[], Static | None],
        frames: Sequence[str],
        frame_seconds: float,
        after: float,
        chip: bool = True,
    ) -> None:
        self._screen = screen
        #: What the chip says, read again at each frame.
        self.caption = label
        self._chip = chip
        self._spot = spot
        self._frames = tuple(frames)
        self._frame_seconds = frame_seconds
        self._at = 0
        self._ticker: Timer | None = None
        self._wait: Timer | None = screen.set_timer(after, self._start)

    def _start(self) -> None:
        if not self._screen.is_attached:
            return
        if self._chip:
            chip = _CHIPS.setdefault(self._screen, _Chip())
            chip.jobs.append(self)
            if chip.widget is None:
                chip.widget = Static("", id="job-chip", markup=False)
                chip.widget.styles.position = "absolute"
                chip.widget.styles.layer = "job"
                chip.widget.styles.height = 1
                self._screen.mount(chip.widget)
        self._tick()
        self._ticker = self._screen.set_interval(self._frame_seconds, self._tick)

    def _draw(self, chip: _Chip, frame: str) -> None:
        """The chip at the right of the page's hint line, or of the status line
        on the start screen. The line's words end before it."""
        if chip.widget is None:
            return
        width = cell_len(self.caption) + 3
        found = self._screen.query(HintLine) or self._screen.query("#status")
        if found:
            line = chip.line = found.first()
            around = line.styles.padding
            line.styles.padding = (around.top, width + 1, around.bottom, around.left)
            region = line.region
            x, y = region.right - width, region.bottom - 1
        else:
            x = self._screen.size.width - width
            y = self._screen.size.height - 1
        chip.widget.styles.width = width
        chip.widget.styles.offset = (max(0, x), max(0, y))
        chip.widget.update(f"{frame} {self.caption}")

    def _bare(self, words: Content) -> Content:
        for frame in self._frames:
            if words.plain.startswith(f"{frame} "):
                return words[len(frame) + 1 :]
        return words

    def _spin(self, frame: str | None) -> None:
        """Put ``frame`` before the spot's words, or take it away. The words
        keep their styles, and are never read as markup."""
        spot = self._spot()
        if spot is None or not spot.is_attached:
            return
        shown = spot.render()
        if not isinstance(shown, Content):
            return
        words = self._bare(shown)
        if frame is None:
            if words.plain != shown.plain:
                spot.update(words)
        elif words.plain and spot.display:
            spot.update(Content.assemble(f"{frame} ", words))

    def _tick(self) -> None:
        frame = self._frames[self._at % len(self._frames)]
        self._at += 1
        chip = _CHIPS.get(self._screen)
        if chip is not None and chip.jobs and chip.jobs[-1] is self:
            self._draw(chip, frame)
        self._spin(frame)

    def stop(self) -> None:
        for timer in (self._wait, self._ticker):
            if timer is not None:
                timer.stop()
        self._wait = self._ticker = None
        if not self._chip:
            if self._screen.is_attached:
                self._spin(None)
            return
        chip = _CHIPS.get(self._screen)
        if chip is None or self not in chip.jobs:
            return
        chip.jobs.remove(self)
        if self._screen.is_attached:
            self._spin(None)
        if chip.jobs:
            return  # the chip stays for the jobs still running
        if chip.widget is not None:
            chip.widget.remove()
        if chip.line is not None:
            chip.line.styles.clear_rule("padding")
            chip.line.refresh(layout=True)
        del _CHIPS[self._screen]


class RemovalUndo:
    """The stores' own undo, loaded at the first removal: it brings in the
    inference stack, which the app's start leaves out."""

    def take(
        self, names: Sequence[str], connection_ids: Sequence[str]
    ) -> ModelRemovalSnapshot:
        from omnimarket.handlers import model_removal_undo

        return model_removal_undo.take(names, connection_ids)

    def seal(self, snapshot: ModelRemovalSnapshot) -> None:
        from omnimarket.handlers import model_removal_undo

        model_removal_undo.seal(snapshot)

    def put_back(self, snapshot: ModelRemovalSnapshot) -> bool:
        from omnimarket.handlers import model_removal_undo

        return model_removal_undo.put_back(snapshot)


def _clean(words: str, limit: int) -> str:
    """Text that cannot end the escape it is written inside, or start another."""
    kept = "".join(c if c.isprintable() else " " for c in words).replace(";", ",")
    kept = " ".join(kept.split())
    return kept if len(kept) <= limit else kept[: limit - 1] + _CUT


def terminal_notification(title: str, body: str, *, failed: bool) -> tuple[str, ...]:
    """OSC 777 and OSC 9, each ended by ST so that a bell is only ever the
    failure's own."""
    title, body = _clean(title, 40), _clean(body, 120)
    written = (
        f"\x1b]777;notify;{title};{body}\x1b\\",
        f"\x1b]9;{title}: {body}\x1b\\",
    )
    return (*written, "\a") if failed else written


class NotificationStore:
    """Settings' desktop notification switch, kept for the next start."""

    @staticmethod
    def _path() -> Path:
        return Path.home() / ".config" / "onex" / "tui-notifications.json"

    @classmethod
    def load(cls) -> bool:
        try:
            saved = json.loads(cls._path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        return not (isinstance(saved, dict) and saved.get("desktop") is False)

    @classmethod
    def _saved(cls) -> dict[str, object]:
        try:
            saved = json.loads(cls._path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return saved if isinstance(saved, dict) else {}

    @classmethod
    def _write(cls, key: str, on: bool) -> bool:
        """Keep ``key`` beside the other switches saved in the same file."""
        path = cls._path()
        saved = {**cls._saved(), key: on}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(saved), encoding="utf-8")
        except OSError:
            _LOG.warning("could not save the %s switch", key, exc_info=True)
            return False
        return True

    @classmethod
    def save(cls, on: bool) -> bool:
        return cls._write("desktop", on)

    @classmethod
    def load_motion(cls) -> bool:
        """Settings' Motion switch (operator request 2026-12-06, E5): on unless
        it was turned off."""
        return cls._saved().get("motion") is not False

    @classmethod
    def save_motion(cls, on: bool) -> bool:
        return cls._write("motion", on)


__all__ = [
    "NotificationStore",
    "RemovalUndo",
    "SlowJob",
    "ToastApp",
    "ToastStack",
    "terminal_notification",
]
