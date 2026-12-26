# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the onex TUI keeps over the restart after an update (OMN-26620 AC233): the page,
the output, the typed text and what goes with them.

The onex before the restart writes them to a private file with its process number, which
``os.execv`` keeps; the new one reads that file once and removes it. Everything here is
imported when onex starts, for by the restart its files are already the new ones.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import stat
import time
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from rich.console import (
    Console,
    ConsoleOptions,
    JustifyMethod,
    OverflowMethod,
    RenderableType,
    RenderResult,
)
from rich.segment import Segment
from rich.style import Style
from rich.text import Span, Text

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.handlers.private_files import private_new
from omnimarket.handlers.provider_secret_scrubbing import scrub_key_values
from omnimarket.nodes.node_onex_setup_effect.cli_theme import (
    active_colours,
    colours_for,
    recolour,
)
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    ModelTuiTheme,
    tui_design,
)
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _say,
    sign_in_required,
    signed_in_account,
)
from omnimarket.nodes.node_onex_setup_effect.tui_follow_up import Talk
from omnimarket.nodes.node_onex_setup_effect.tui_output import (
    DoneTask,
    OutputBlock,
    OutputPane,
    RunCard,
    answer_renderable,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    from textual.app import App
    from textual.screen import Screen

__all__ = [
    "KEEP_CHARACTERS",
    "ModelKeptBlock",
    "ModelKeptSession",
    "RestartStore",
    "add_note",
    "bring_back",
    "remember",
    "remembered",
]

_LOG = logging.getLogger(__name__)


def _bound(name: str) -> int:
    return int(
        packaged_contract_value(
            "omnimarket.nodes.node_onex_setup_effect", "tui_bounds", name
        )
    )


#: What is kept of the output, newest first; drawing all of a long session takes seconds.
KEEP_CHARACTERS = _bound("restart_keep_characters")
_KEEP_BLOCKS = _bound("restart_keep_blocks")
#: A file older than this belongs to no restart that is under way.
_FRESH_SECONDS = _bound("restart_fresh_seconds")
#: A file of a process that is gone is removed after this long.
_LEFTOVER_SECONDS = _bound("restart_leftover_seconds")

#: What the file is written as. Fields may be added to it; another number is another file.
_FORMAT = 1
_NAME = re.compile(r"restart-(\d+)\.(?:json|tmp)")
#: The pages besides the tabs; no other word of a file is run.
_PAGES = ("settings", "privacy", "themes", "resume")


class RestartStore:
    """The folder the file is in."""

    _folder = tui_design().kept.restart

    @classmethod
    def folder(cls) -> Path:
        return cls._folder


class ModelKeptBlock(BaseModel):
    """One block of the output as plain data."""

    model_config = ConfigDict(extra="ignore")

    #: How it is drawn: "text", "answer", "card", and anything else as its words.
    look: str = ""
    #: The kind it was written as: user, answer, facts, or none.
    kind: str = ""
    plain: str = ""
    style: str = ""
    spans: tuple[tuple[int, int, str], ...] = ()
    justify: JustifyMethod | None = None
    overflow: OverflowMethod | None = None
    no_wrap: bool | None = None
    record: dict[str, str | int | float | None] = Field(default_factory=dict)
    saved: float | None = None
    run: str = ""


class ModelKeptSession(BaseModel):
    """What a session goes on with after the restart. A field that another onex added is
    passed over, and one that it left out has its default."""

    model_config = ConfigDict(extra="ignore")

    written: float
    #: The onex that wrote it: the one that reads it says so when it is another one.
    version: str = ""
    #: Why the old onex starts again, when the new one could not take its place.
    note: str = ""
    account: str | None = None
    page: str = ""
    typed: str = ""
    cursor: int = 0
    history: tuple[str, ...] = ()
    #: Whether the tasks of earlier days are in ``history`` already.
    earlier_read: bool = False
    talk: Talk = Talk()
    cloud_person: str | None = None
    pasted: tuple[tuple[str, str], ...] = ()
    taken_files: tuple[str, ...] = ()
    opened: datetime | None = None
    done: tuple[DoneTask, ...] = ()
    kept_task: str | None = None
    started: bool = False
    offer_copy: bool = False
    left_out: bool = False
    colours: dict[str, Any] = Field(default_factory=dict)
    blocks: tuple[ModelKeptBlock, ...] = ()
    #: It waits for a sign-in: from then on only the same person gets it.
    held: bool = Field(default=False, exclude=True)

    @property
    def last_run(self) -> str:
        """The run of the newest card."""
        return next((b.run for b in reversed(self.blocks) if b.look == "card"), "")


def _path() -> Path:
    return RestartStore.folder() / f"restart-{os.getpid()}.json"


def _block(block: OutputBlock) -> ModelKeptBlock:
    kind = next(
        (k for k in ("user", "answer", "facts") if block.has_class(f"-{k}")), ""
    )
    source = block.source
    if kind == "answer":
        return ModelKeptBlock(look="answer", kind=kind, plain=block.plain)
    if isinstance(source, RunCard):
        record, saved, run = source.facts()
        return ModelKeptBlock(
            look="card",
            kind=kind,
            plain=block.plain,
            record=record,
            saved=saved,
            run=run,
        )
    if isinstance(source, Text):
        return ModelKeptBlock(
            look="text",
            kind=kind,
            plain=source.plain,
            style=str(source.style),
            spans=tuple((s.start, s.end, str(s.style)) for s in source.spans),
            justify=source.justify,
            overflow=source.overflow,
            no_wrap=source.no_wrap,
        )
    return ModelKeptBlock(kind=kind, plain=block.plain)


def _newest(blocks: list[OutputBlock]) -> tuple[list[ModelKeptBlock], bool]:
    """The newest blocks within the bounds, the newest answer among them, and whether any
    were left out."""
    # That a newer onex is there is over: the one that reads this looks for itself.
    shown = [one for one in blocks if one.display and not one.has_class("-newer")]
    kept: list[ModelKeptBlock] = []
    room = KEEP_CHARACTERS
    for block in reversed(shown):
        room -= len(block.plain)
        if kept and (room < 0 or len(kept) >= _KEEP_BLOCKS):
            break
        kept.append(_block(block))
    older = shown[: len(shown) - len(kept)]
    if not any(one.look == "answer" for one in kept):  # ctrl+y copies it
        answers = [block for block in older if block.has_class("-answer")]
        kept += [_block(block) for block in answers[-1:]]
    return kept[::-1], len(kept) < len(shown)


def _without_keys(value: Any) -> Any:
    """``value`` with every provider key in it cut out: a key may be typed into a task."""
    if isinstance(value, str):
        return scrub_key_values(value)
    if isinstance(value, dict):
        return {name: _without_keys(one) for name, one in value.items()}
    if isinstance(value, list | tuple):
        return [_without_keys(one) for one in value]
    return value


def _own_folder(folder: Path) -> None:
    """``folder`` at 0700, and a folder of this user."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    found = folder.stat()
    if found.st_uid != os.getuid():
        raise PermissionError(f"{folder} belongs to another account")
    if stat.S_IMODE(found.st_mode) != 0o700:
        folder.chmod(0o700)


def _put(document: dict[str, Any]) -> None:
    """Write the file for the next onex, whole or not at all."""
    temporary = _path().with_suffix(".tmp")
    try:
        temporary.unlink(missing_ok=True)
        with private_new(temporary) as file:
            json.dump(document, file)
        os.replace(temporary, _path())
    except OSError:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise


class ProtocolKeptApp(Protocol):
    """What the restart asks of the onex TUI."""

    @property
    def screen_stack(self) -> list[Screen[Any]]: ...

    def session_to_keep(self, kept: ModelKeptSession) -> ModelKeptSession: ...

    def take_back(self, kept: ModelKeptSession) -> None: ...

    def gated(self) -> bool: ...

    async def open_tab(self, name: str) -> None: ...

    def change_page(self, go: Callable[[], Coroutine[None, None, None]]) -> None: ...


def _colours(app: ProtocolKeptApp) -> ModelTuiTheme:
    drawing: App[Any] = cast("App[Any]", app)
    return colours_for(drawing)


def remember(app: ProtocolKeptApp, page: str = "", version: str = "") -> None:
    """Keep what the new onex shows again, with ``page`` the open one; call it right before
    ``app.exit(RESTART)``. It never raises: onex restarts without it."""
    try:
        account = signed_in_account()
        if account is None and sign_in_required():
            return  # nobody may see it, so nothing is kept
        main = app.screen_stack[0]
        blocks, left_out = _newest(main.query_one("#output", OutputPane).blocks)
        kept = app.session_to_keep(
            ModelKeptSession(
                written=time.time(),
                version=version,
                account=account,
                page=page,
                blocks=tuple(blocks),
                left_out=left_out,
                colours=_colours(app).model_dump(mode="json"),
            )
        )
        document = _without_keys(kept.model_dump(mode="json"))
        _own_folder(RestartStore.folder())
        _put({"format": _FORMAT, **document})
    except Exception as error:  # the restart goes on whatever this is
        # The error may quote what was typed: only its kind is logged.
        _LOG.warning("the session is not kept: %s", type(error).__name__)


def add_note(said: str) -> None:
    """Have the next onex say this: it is the old one again. Where nothing was kept, the
    terminal is the only place that says it."""
    with contextlib.suppress(OSError, ValueError):
        _put({**json.loads(_path().read_text(encoding="utf-8")), "note": said})


def _read(path: Path) -> str | None:
    """What is in ``path``, when it is a private file of this user; it is removed."""
    try:
        number = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        number = None
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)
    if number is None:
        return None
    with os.fdopen(number, "rb") as file:
        found = os.fstat(file.fileno())
        private = stat.S_ISREG(found.st_mode) and not found.st_mode & 0o077
        if not private or found.st_uid != os.getuid():
            return None
        return file.read().decode("utf-8")


def _running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):  # it is another account's, or cannot be told
        return True
    return True


def _remove_leftovers(folder: Path) -> None:
    """Files of a restart that never came hold what a person wrote."""
    old = time.time() - _LEFTOVER_SECONDS
    for path in folder.glob("restart-*"):
        named = _NAME.fullmatch(path.name)
        if named is None:
            continue
        with contextlib.suppress(OSError):
            if path.lstat().st_mtime < old and not _running(int(named.group(1))):
                path.unlink()


def remembered() -> ModelKeptSession | None:
    """What the onex before the restart kept, once; None when there is nothing to use."""
    try:
        text = _read(_path())
        _remove_leftovers(RestartStore.folder())
        if text is None:
            return None
        document = json.loads(text)
        if not isinstance(document, dict) or document.get("format") != _FORMAT:
            return None
        kept = ModelKeptSession.model_validate(document)
    except (OSError, ValueError, ValidationError, RecursionError) as error:
        _LOG.warning("what was kept cannot be read: %s", type(error).__name__)
        return None
    age = time.time() - kept.written
    return kept if abs(age) <= _FRESH_SECONDS else None


def _text(
    block: ModelKeptBlock, then: ModelTuiTheme | None, app: ProtocolKeptApp
) -> Text:
    """A written line again, in the colours of the theme that is on."""
    text = Text(
        block.plain,
        style=block.style,
        justify=block.justify,
        overflow=block.overflow,
        no_wrap=block.no_wrap,
        spans=[Span(start, end, style) for start, end, style in block.spans],
    )
    try:
        for style in (block.style, *(span[2] for span in block.spans)):
            Style.parse(style)
    except Exception:  # a style of another onex: the words alone
        return Text(block.plain)
    now = _colours(app)
    return recolour(text, then, now) if then is not None and then != now else text


class _Drawn:
    """A restored answer, laid out once for each width and theme: Textual asks for it
    several times over, and a long answer takes a noticeable part of a second each time."""

    def __init__(self, inner: RenderableType) -> None:
        self._inner = inner
        self._at: dict[tuple[int, int | None, str], list[Segment]] = {}

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        size = (options.max_width, options.height, active_colours().name)
        if size not in self._at:
            self._at[size] = list(console.render(self._inner, options))
        yield from self._at[size]


def _write(app: ProtocolKeptApp, pane: OutputPane, kept: ModelKeptSession) -> None:
    then = None
    with contextlib.suppress(ValidationError):  # another onex's theme: as they are
        then = ModelTuiTheme.model_validate(kept.colours)
    if kept.left_out:
        pane.write(Text(_say("restart_left_out"), style=_style("muted")))
    for block in kept.blocks:
        if block.look == "answer":
            drawn = _Drawn(answer_renderable(block.plain))
            pane.write(drawn, kind=block.kind, plain=block.plain)
        elif block.look == "card":
            card = RunCard(block.record, block.saved, block.run)
            pane.write(card, kind=block.kind, plain=block.plain)
        elif block.look == "text":
            line = _text(block, then, app)
            pane.write(line, kind=block.kind, plain=block.plain)
        else:
            pane.write(Text(block.plain), kind=block.kind, plain=block.plain)


def bring_back(app: ProtocolKeptApp, kept: ModelKeptSession) -> bool:
    """Show ``kept`` again. False while it waits for a sign-in: call it again then. True
    when it is shown, or is not this person's and is dropped."""
    account = signed_in_account()
    if account is None and sign_in_required():
        kept.held = True
        return False
    if app.gated():
        return False
    # Signed out where no sign-in is asked, the screen keeps its text, as after /logout;
    # not once the sign-in screen has covered it.
    other = kept.account is not None and account != kept.account
    if other and (account is not None or kept.held):
        return True
    try:
        main = app.screen_stack[0]
        _write(app, main.query_one("#output", OutputPane), kept)
        app.take_back(kept)
        if kept.page in (*(tab.id for tab in tui_design().tabs), *_PAGES):
            app.change_page(partial(app.open_tab, kept.page))
    except Exception as error:  # onex starts whatever the file holds
        _LOG.warning("the session cannot be shown again: %s", type(error).__name__)
    return True
