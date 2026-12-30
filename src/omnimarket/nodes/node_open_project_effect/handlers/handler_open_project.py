# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which folder a delegated model may read (OMN-28180, OMN-28191).

A terminal opens in the home folder, and a model must not be offered all of it. The Claude
Code hook runs onex there too, which keeps the project's Python files off its import path,
and hands over the open project in a setting, after dropping any value it was started with.
The setting is not asked in a project. A person who sets it in a shell and runs onex in the
home folder does choose the folder to read. That one may not be or hold home either.
"""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

from omnimarket.handlers.process_environment import (
    export_to_process_environment,
    process_environment,
)
from omnimarket.models.open_project import (
    ModelOpenProjectRequest,
    ModelOpenProjectResult,
)

_SETTING = "ONEX_DELEGATE_PROJECT_FOLDER"


class HandlerOpenProject:
    """Tells the folder a model may read, and hands one to the programs started here."""

    def handle(self, request: ModelOpenProjectRequest) -> ModelOpenProjectResult:
        if request.hand_over:
            export_to_process_environment(_SETTING, "")
            if isinstance(request.folder, str) and os.path.isdir(request.folder):
                # ValueError: a path that no program can be given.
                with contextlib.suppress(ValueError):
                    export_to_process_environment(_SETTING, request.folder)
        here = Path.cwd()
        if not _is_or_holds_home(here):
            return ModelOpenProjectResult(root=here)
        handed = _handed_folder()
        if handed is None or _is_or_holds_home(handed):
            return ModelOpenProjectResult()
        return ModelOpenProjectResult(root=handed)


def _handed_folder() -> Path | None:
    """The open project the Claude Code hook handed over, when it can be read."""
    folder = process_environment().get(_SETTING, "")
    readable = (
        os.path.isabs(folder)
        and os.path.isdir(folder)
        and os.access(folder, os.R_OK | os.X_OK)
    )
    return Path(folder) if readable else None


def _path_on_disk(folder: Path) -> Path | None:
    """``folder`` by its path on the disk itself, or None when it cannot be told.

    macOS shows the home folders at two paths, and only the system knows the
    longer one, which goes through the volume that holds them.
    """
    if sys.platform != "darwin":
        return folder
    import fcntl  # Windows has none

    with contextlib.suppress(OSError):
        opened = os.open(folder, os.O_RDONLY)
        try:
            # F_GETPATH_NOFIRMLINK in macOS's fcntl.h; Python does not name it.
            said = fcntl.fcntl(opened, 102, bytes(1024))
        finally:
            os.close(opened)
        return Path(os.fsdecode(said.rstrip(b"\0")))
    return None


def _holds(folder: Path, home: Path) -> bool:
    """Whether ``home`` is ``folder``, or is reached from it by its own last names.

    Comparing parents misses the macOS data volume, which holds the home folders but
    is not one of their parents (OMN-28180)."""
    names = home.parts[1:]
    for start in range(len(names) + 1):
        with contextlib.suppress(OSError):
            if folder.joinpath(*names[start:]).samefile(home):
                return True
    return False


def _is_or_holds_home(folder: Path) -> bool:
    """Whether ``folder`` is the home folder or above it, or that cannot be told.

    Both ``~`` and the account's own home count, for ``HOME`` can name another folder.
    ``samefile`` sees through links and letter case. With no home that can be opened,
    nothing is offered; an empty ``HOME`` reads as ``/``.
    """
    named: list[Path] = []
    with contextlib.suppress(RuntimeError):
        named.append(Path("~").expanduser())
    # Windows has no pwd module, and a container user may have no account entry.
    with contextlib.suppress(ImportError, KeyError):
        import pwd

        named.append(Path(pwd.getpwuid(os.getuid()).pw_dir))
    # os.path.isdir, for Path.is_dir raises on a folder this user may not open.
    homes = [home.resolve() for home in named if os.path.isdir(home)]
    homes = [home for home in homes if home != Path("/")]
    again = [path for home in homes if (path := _path_on_disk(home))]
    # With a home whose other path is not known, any folder may be above it.
    if not homes or len(again) < len(homes):
        return True
    return any(_holds(folder, home) for home in homes + again)
