# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Remove a unit's superseded branch-install revision folders after a successful install (OMN-26097).

A branch install makes one clone, with its virtual environment, per revision under
``<registry_root>/.onex_state/branch-installs/<unit>/<revision>/``. A folder is kept while an install record, a
rendered unit file, the unit's kept previous copy or a live process names it, and the node contract declares how many
further revisions stay. Only real revision folders directly inside the unit's own directory are candidates: a symlink
is never followed or removed. When a record, a unit file or the process list cannot be read, nothing is removed.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress
from pathlib import Path

from omnimarket.handlers.lock_environment import remove_tree

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]

INSTALLS = ".onex_state/branch-installs"
REVISION_FOLDER = re.compile(r"[0-9a-f]{12}")
UNIT_DIRECTORIES = (".config/systemd/user", "Library/LaunchAgents")


def record_texts(state_directories: Iterable[Path]) -> Iterator[bytes]:
    """Every install record and every file of every kept previous copy; a record that does not parse raises."""
    for state in state_directories:
        if not state.is_dir():
            continue
        for entry in state.iterdir():
            if entry.name.endswith(".installed.json"):
                content = entry.read_bytes()
                json.loads(content)
                yield content
            elif entry.name.endswith(".previous") and entry.is_dir():
                for kept in entry.iterdir():
                    if kept.is_file():
                        yield kept.read_bytes()


def unit_file_texts(home: Path) -> Iterator[bytes]:
    """The text of every rendered unit file, drop-ins included, and the target of every link among them."""

    def refuse(error: OSError) -> None:
        raise error

    for relative in UNIT_DIRECTORIES:
        directory = home / relative
        if not directory.is_dir():
            continue
        for parent, _, names in os.walk(directory, onerror=refuse):
            for name in names:
                path = Path(parent) / name
                if path.is_symlink():
                    yield os.fsencode(path.readlink())
                    if not path.exists():
                        continue
                yield path.read_bytes()


def process_texts(run: Runner, processes: Path) -> Iterator[bytes]:
    """What each live process names: command line, working directory, program, open and mapped files.

    A process of another account refuses some of these reads; what it does show is still used. Without a ``/proc``
    (macOS) the same is asked of ``ps`` and ``lsof``, and either one failing to answer raises.
    """
    if not processes.is_dir():
        for argv in (["ps", "-axww", "-o", "command="], ["lsof", "-n", "-P", "-Fn"]):
            done = run(argv)
            if not done.stdout.strip():
                raise OSError(f"{argv[0]} listed no process: {done.stderr.strip()}")
            yield os.fsencode(done.stdout)
        return
    for process in processes.iterdir():
        if not process.name.isdigit():
            continue
        for name in ("cmdline", "maps"):
            with suppress(PermissionError, FileNotFoundError, ProcessLookupError):
                yield (process / name).read_bytes()
        links = [process / "cwd", process / "exe"]
        with suppress(PermissionError, FileNotFoundError, ProcessLookupError):
            links += list((process / "fd").iterdir())
        for link in links:
            with suppress(PermissionError, FileNotFoundError, ProcessLookupError):
                yield os.fsencode(link.readlink())


def prune_branch_installs(
    *,
    registry_root: Path,
    home: Path,
    unit: str,
    installed: Path,
    state_directories: Iterable[Path],
    extra_revisions: int,
    run: Runner,
    processes: Path = Path("/proc"),
) -> str:
    """Remove the unit's unnamed revision folders; returns the lines the install result reports.

    ``installed`` is the project the install that just succeeded runs, whose folder is always kept.
    """
    installs = registry_root / INSTALLS
    directory = installs / unit
    if installs.is_symlink() or directory.is_symlink() or not directory.is_dir():
        return ""
    try:
        folders = [
            entry
            for entry in directory.iterdir()
            if REVISION_FOLDER.fullmatch(entry.name)
            and entry.is_dir()
            and not entry.is_symlink()
        ]
        named = {
            f.name: os.fsencode(f"branch-installs/{unit}/{f.name}") for f in folders
        }
        unnamed = {f for f in folders if not installed.is_relative_to(f)}
        for texts in (
            record_texts(state_directories),
            unit_file_texts(home),
            process_texts(run, processes),
        ):
            for text in texts:
                unnamed = {f for f in unnamed if named[f.name] not in text}
        newest_first = sorted(
            unnamed, key=lambda f: (f.stat().st_mtime, f.name), reverse=True
        )
    except (OSError, ValueError) as exc:
        return f"no superseded revision folder was removed, a reference could not be read: {exc}\n"
    lines = ""
    for folder in newest_first[extra_revisions:]:
        try:
            remove_tree(folder)
        except OSError as exc:
            lines += f"could not remove superseded revision folder {folder}: {exc}\n"
        else:
            lines += f"removed superseded revision folder {folder}\n"
    return lines
