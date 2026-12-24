# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The files ``@`` offers in the onex TUI, and the text of those a task names (OMN-26620 AC202).

The rule for what may be read is the one for a model's own file tools (OMN-28180):
nothing outside the folder onex was started in, no secret file, and in the home folder
nothing at all.
"""

from __future__ import annotations

import contextlib
import heapq
import os
import re
import subprocess
from collections.abc import Iterable, Iterator
from itertools import chain, islice
from pathlib import Path

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.handlers.task_context import ChosenFile
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.read_only_file_tools import (
    ReadOnlyFileTools,
    file_tools_root,
)

__all__ = ["file_to_explain", "files_of", "files_offered", "names_here", "typed_name"]

#: Folders nobody chooses a file from, where git does not say what to leave out.
_NOT_WALKED = frozenset(("node_modules", "__pycache__"))
_GIT_SECONDS = int(
    packaged_contract_value(
        "omnimarket.nodes.node_onex_setup_effect",
        "tui_bounds",
        "git_read_seconds",
    )
)
#: How many names are looked at for one list of offers.
_LOOKED_AT = 500
#: What a first task can be about: code, or else text.
_CODE = re.compile(
    r"\.(?:py|jsx?|tsx?|go|rs|java|kt|swift|rb|php|cc?|cpp|cs|scala|sh)$"
)
_TEXT = re.compile(r"\.(?:md|rst|txt)$")
#: Files that say little about the project, and those in a folder that is hidden.
_ASIDE = re.compile(
    r"(?:^|/)\.|(?:^|[/_.-])(?:__init__|setup|config|conftest|tests?|spec)(?:[/_.-]|$)"
)
#: A slow model explains this many characters in a short while.
_SHORT = 12_000
#: How many files are read to find a short one.
_READ = 50
#: An ``@`` that begins a word, as the one in an address does not.
_AT = r"(?:^|(?<=[\s(\[{\"'`]))@"
#: What can follow a file's name in a sentence, and before that its ``'s``.
_AFTER_A_NAME = ".,;:!?)]}\"'`"
_ITS = r"(?:['\u2019]s)?"


def names_here(most: int) -> tuple[str, ...]:
    """The files of this project by path, at most ``most``; whether they may be read is
    not asked yet, for that takes long in a large project."""
    root = file_tools_root()
    if root is None:
        return ()
    return tuple(islice(_by_git(root) if _knows_git(root) else _walked(root), most))


def _knows_git(root: Path) -> bool:
    """Asked first: on a Mac without git, starting it opens an install window."""
    return any((folder / ".git").exists() for folder in (root, *root.parents))


def _by_git(root: Path) -> Iterable[str]:
    """What git tracks or could, so nothing it ignores."""
    try:
        done = subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"],
            cwd=root,
            capture_output=True,
            timeout=_GIT_SECONDS,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return _walked(root)
    return [os.fsdecode(name) for name in done.stdout.split(b"\0") if name]


def _walked(root: Path) -> Iterator[str]:
    for folder, folders, names in os.walk(root):
        folders[:] = sorted(
            one for one in folders if one[0] != "." and one not in _NOT_WALKED
        )
        for name in sorted(names):
            yield Path(folder, name).relative_to(root).as_posix()


def files_offered(names: Iterable[str], typed: str, rows: int) -> list[str]:
    """The first ``rows`` files of ``names`` whose path holds ``typed`` and that may be
    read; before the others those whose own name begins with it. One pass, for it runs at
    every key; a name that would write to the screen is not offered."""
    root = file_tools_root()
    if root is None:
        return []
    typed = typed.casefold()
    places: tuple[list[str], ...] = ([], [], [], [])
    for name in names:
        path = name.casefold()
        if typed in path and name.isprintable():
            own = path.rsplit("/", 1)[-1]
            places[
                2 * (not own.startswith(typed)) + (not path.startswith(typed))
            ].append(name)
            if len(places[0]) == _LOOKED_AT:
                break
    may_read = ReadOnlyFileTools(root).may_read
    found = islice(chain(*places), _LOOKED_AT)
    return list(islice(filter(may_read, found), rows))


def file_to_explain(names: Iterable[str]) -> str | None:
    """The one of ``names`` for a first task (AC217): code before text, then the nearest
    to the top of the project with the shortest name. It can go along, it is not empty,
    and it is short unless all are long.
    """
    root = file_tools_root()
    if root is None:
        return None

    def rank(name: str) -> tuple[bool, bool, int, int, str]:
        low = name.lower()
        aside = bool(_ASIDE.search(low))
        return not _CODE.search(low), aside, name.count("/"), len(name), name

    fit = (
        one for one in names if _CODE.search(low := one.lower()) or _TEXT.search(low)
    )
    tools = ReadOnlyFileTools(root)
    long = None
    for name in heapq.nsmallest(_READ, filter(str.isprintable, fit), key=rank):
        read = tools.call("read_file", {"path": name})
        if read["ok"] and read["result"].strip():
            if len(read["result"]) <= _SHORT:
                return name
            long = long or name
    return long


def typed_name(before: str) -> str | None:
    """What of a file's name stands before the cursor, or None when it is in no name."""
    found = re.search(_AT + r"(\S*)$", before)
    return None if found is None else found[1]


def files_of(
    task: str, chosen: Iterable[str]
) -> tuple[tuple[ChosenFile, ...], dict[str, str]]:
    """The files that ``task`` names with ``@``, and by name why one cannot go along.

    ``chosen`` are those taken from the menu, whose names may hold spaces. A name typed by
    hand counts when there is such a file; any other word after an ``@`` is only text.
    """
    root = file_tools_root()
    here = root or Path.cwd()
    at: dict[str, int] = {}
    ends = rf"(?={_ITS}[{re.escape(_AFTER_A_NAME)}]*(?:\s|$))"
    for name in sorted(chosen, key=len, reverse=True):
        whole = re.compile(_AT + re.escape(name) + ends)
        if found := whole.search(task):
            at[name] = found.start()
            task = whole.sub(lambda one: " " * len(one[0]), task)
    for word in re.finditer(_AT + r"(\S+)", task):
        short = word[1].rstrip(_AFTER_A_NAME)
        for name in (word[1], short, re.sub(_ITS + "$", "", short)):
            path = here / _meant(name)
            if os.path.lexists(path) and not os.path.isdir(path):
                at.setdefault(name, word.start())
                break
    if root is None:
        return (), dict.fromkeys(sorted(at, key=at.__getitem__), "home")
    tools = ReadOnlyFileTools(root)
    files: list[ChosenFile] = []
    refused: dict[str, str] = {}
    for name in sorted(at, key=at.__getitem__):
        read = tools.call("read_file", {"path": str(_meant(name))})
        if read["ok"]:
            files.append(ChosenFile(name, read["result"]))
        else:
            refused[name] = _why(read["error"])
    return tuple(files), refused


def _meant(name: str) -> Path:
    """``~/`` in a name is the home folder, as in a terminal."""
    with contextlib.suppress(RuntimeError):  # ~ and a name that is no account here
        return Path(name).expanduser()
    return Path(name)


def _why(error: str) -> str:
    for word, why in (("secret", "secret"), ("outside", "outside"), ("limit", "large")):
        if word in error:
            return why
    return "unreadable"
