# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Put a new onex in the place of the installed one, in one step (OMN-26620 AC228).

``uv tool install`` removes the installed tool before it has downloaded the new one. An update
that is stopped there, or loses its connection, leaves no onex at all. So ``onex update`` and the
installer let uv prepare the new environment in a folder of its own beside the installed one, and
``put_in_place`` then makes it the installed one.

Standard library only: the installer carries these functions and runs them with the Python of the
onex it has prepared. They stand in a shell script between single quotes, so their text has no
backticks.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import shutil
import signal
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from omnimarket.handlers.atomic_exchange import exchange_paths
from omnimarket.handlers.venv_build_aside import point_scripts_at


def recorded_commands(environment: Path) -> dict[str, Path]:
    """The commands that uv recorded for the environment of a tool, each with its launcher."""
    try:
        text = (environment / "uv-receipt.toml").read_text(encoding="utf-8")
    except OSError:
        return {}
    entries = tomllib.loads(text)["tool"].get("entrypoints", [])
    return {entry["name"]: Path(entry["install-path"]) for entry in entries}


@contextlib.contextmanager
def undisturbed() -> Iterator[None]:
    """Let ctrl+c and the end of the terminal wait until this has ended."""
    came: list[int] = []
    before: dict[signal.Signals, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            before[number] = signal.signal(number, lambda got, _: came.append(got))
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
        for one in came:
            signal.raise_signal(one)


def take_the_place(new: Path, live: Path) -> None:
    """Exchange the two folders in one step, or move new when nothing is at live."""
    if live.exists():
        exchange_paths(new, live)
    else:
        live.parent.mkdir(parents=True, exist_ok=True)
        new.rename(live)


def copy_into_place(new: Path, live: Path) -> None:
    """Give a copy of new the place of live, when new is on another disk.

    The own layer of a container image cannot exchange folders: there the installed one goes
    first, when all of it can be removed. If that fails halfway, or this program is killed, the
    copy is left, and the next update or install removes it by its name.
    """
    copy = live.with_name(f"onex-update-{os.getpid()}.new")
    whole = True
    try:
        shutil.copytree(new, copy, symlinks=True)
        try:
            take_the_place(copy, live)
        except OSError:
            if not all(os.access(folder, os.W_OK) for folder, _, _ in os.walk(live)):
                raise
            whole = False
            shutil.rmtree(live)
            copy.rename(live)
            whole = True
    finally:
        if whole:
            shutil.rmtree(copy, ignore_errors=True)


@undisturbed()
def put_in_place(new: Path, live: Path, launchers: Path) -> None:
    """Make the environment at new the one at live, with its commands in launchers.

    What was at live can lie at new afterwards, for the caller to remove. Raises, with nothing
    changed, FileExistsError when the file of another program has the place of a command, and
    PermissionError with the folder of the commands when a new one cannot be put there.
    """
    own = (live / "bin").resolve()
    commands = recorded_commands(new)
    missing = []
    for name in commands:
        place = launchers / name
        if not os.path.lexists(place):
            missing.append(place)
        elif place.resolve().parent != own:
            raise FileExistsError(str(place))
    launchers.mkdir(parents=True, exist_ok=True)
    if missing and not os.access(launchers, os.W_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(launchers))
    gone = [
        place
        for name, place in recorded_commands(live).items()
        if name not in commands and place.resolve().parent == own
    ]
    point_scripts_at(new, live)
    receipt = new / "uv-receipt.toml"
    text = receipt.read_text(encoding="utf-8")
    for name, place in commands.items():
        text = text.replace(str(place), str(launchers / name))
    receipt.write_text(text, encoding="utf-8")
    try:
        take_the_place(new, live)
    except OSError:
        copy_into_place(new, live)
    for place in missing:
        place.symlink_to(live / "bin" / place.name)
    for place in gone:
        with contextlib.suppress(OSError):  # where nothing can be written, it stays
            place.unlink()


class _TaskRunsError(Exception):
    """A task runs with the files that are to be exchanged."""


def _a_task_runs() -> None:
    raise _TaskRunsError


@contextlib.contextmanager
def no_task(live: Path, look: Callable[[], None]) -> Iterator[None]:
    """Wait until no task runs with the files in live, and let none begin meanwhile.

    A run of a task holds the lock on that folder with others (hold_while_it_runs). look is
    called between the tries: it lets some time pass, and ends the wait by raising.
    """
    if not live.exists():
        yield
        return
    folder = os.open(live, os.O_RDONLY)
    try:
        while True:
            try:
                fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                look()
                continue
            except OSError:  # a file system that knows no locks
                pass
            yield
            return
    finally:
        os.close(folder)


@contextlib.contextmanager
def hold_while_it_runs(live: Path) -> Iterator[bool]:
    """Let no update exchange the files in live while a task runs with them.

    An update that does it at this moment is waited for. Then this gives False: the program has
    begun with the files of the onex before, and has to begin again.
    """
    folder = os.open(live, os.O_RDONLY)
    try:
        with contextlib.suppress(OSError):  # a file system that knows no locks
            fcntl.flock(folder, fcntl.LOCK_SH)
        yield os.path.samestat(os.fstat(folder), live.stat())
    finally:
        os.close(folder)


def task_is_running(live: Path) -> bool:
    """Whether a task runs with the files in live at this moment."""
    try:
        with no_task(live, _a_task_runs):
            return False
    except _TaskRunsError:
        return True


@contextlib.contextmanager
def only_installation(
    tools: Path, seconds: float = 0, look: Callable[[], None] = lambda: None
) -> Iterator[None]:
    """Hold the lock that uv itself takes on the folder of its tools.

    Raises BlockingIOError when another program still has it after so many seconds, in which it
    is tried fifty times. look is called between the tries, and ends the wait by raising.
    """
    tools.mkdir(parents=True, exist_ok=True)
    until = time.monotonic() + seconds
    with (tools / ".lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise
                look()
                time.sleep(seconds / 50)
                continue
            except OSError:  # a file system that knows no locks
                pass
            yield
            return


def installation_runs(tools: Path) -> bool:
    """Whether another program installs a tool in this folder. It is looked at for a second:
    an onex that looks too, or switches to its new version, has the lock for a moment only."""
    if not (tools / ".lock").exists():
        return False
    try:
        with only_installation(tools, 1):
            return False
    except BlockingIOError:
        return True
    except OSError:  # it cannot be opened: what comes next says so
        return False


@contextlib.contextmanager
def between_tasks(
    live: Path,
    seconds: float,
    look: Callable[[], None],
    task_runs: Callable[[], None],
) -> Iterator[None]:
    """Hold uv's lock, and let no task begin, from a moment on at which no task runs.

    While a task runs uv's lock is given back, so other tools can be installed: that may take
    long. task_runs is called before each new try: it lets some time pass, and ends the wait by
    raising. seconds and look are those of only_installation.
    """
    while True:
        with (
            only_installation(live.parent, seconds, look),
            contextlib.ExitStack() as held,
        ):
            try:
                held.enter_context(no_task(live, _a_task_runs))
            except _TaskRunsError:
                pass
            else:
                yield
                return
        task_runs()
