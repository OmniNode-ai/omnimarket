# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The systemctl runner, the environment file read and the refusals of the unit snapshot.

The reader of installed units lives in :mod:`handler_systemd_unit_roots`. Nothing here guesses: a required
environment file that cannot be read raises :class:`UnitSnapshotError`. Two exceptions: a file the
run user cannot open falls back to the paths the host overlay declared it holds, and a regular file
of zero bytes that cannot be opened names no path (OMN-22736).
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from stat import S_ISREG

from omnimarket.handlers.rules_unit_roots import environment_file_paths

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]

#: The service managers asked, as the flag `systemctl` takes.
SCOPES: tuple[str, ...] = ("--user", "--system")
_TIMEOUT_SECONDS = 120.0


class UnitSnapshotError(RuntimeError):
    """The installed units cannot all be read, so no tree may be judged free of them."""


class EnvironmentFileUnreadableError(UnitSnapshotError):
    """The run user may not read an environment file a unit names."""

    def __init__(self, path: str) -> None:
        super().__init__(f"environment file {path}: PermissionError")
        self.path = path


class EnvironmentFileMissingError(UnitSnapshotError):
    """A required environment file of a unit does not exist."""

    def __init__(self, path: str) -> None:
        super().__init__(f"environment file {path} is missing")
        self.path = path


def run_command(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise UnitSnapshotError(f"{command[0]}: {type(exc).__name__}") from exc


def _read_environment_file(
    path: str,
    optional: bool,
    declared: Mapping[str, Sequence[str]] | None = None,
    read_file: Callable[[str], str] | None = None,
) -> frozenset[str]:
    try:
        text = (
            read_file(path)
            if read_file is not None
            else Path(path).read_text(encoding="utf-8")
        )
        return environment_file_paths(text)
    except FileNotFoundError:
        if optional:
            return frozenset()
        raise EnvironmentFileMissingError(path) from None
    except PermissionError:
        # A file the run user cannot open: use the paths the host overlay declared it holds.
        if declared is not None and path in declared:
            return frozenset(p.rstrip("/") for p in declared[path])
        # A regular file of zero bytes holds no path. stat needs no read permission; a file
        # whose size cannot be read falls through and still refuses.
        with suppress(OSError):
            info = Path(path).stat()
            if S_ISREG(info.st_mode) and not info.st_size:
                return frozenset()
        raise EnvironmentFileUnreadableError(path) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise UnitSnapshotError(
            f"environment file {path}: {type(exc).__name__}"
        ) from exc
