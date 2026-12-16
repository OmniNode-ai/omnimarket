# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The executable of a ledger read command, checked against the host before a read runs it (OMN-23588).

A read route names a command in an environment variable. When its first word is a path the host lacks, every read
fails on a file error and the reading ends as one generic reason an hour. Both readers of that route, the reading
writer and the host reading node, name the path (``read-command-binary-absent:<path>``) through this module, and
the host reading node first looks for the same executable in the registry root's dispatch venv, the interpreter
fallback of the ledger rows reader (OMN-26387).
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DISPATCH_VENV_BIN = ".onex-dispatch-venv/bin"
ABSENT_REASON = "read-command-binary-absent"


def _executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def read_command_binary_absent(
    command_env: str, environ: Mapping[str, str]
) -> str | None:
    """The path of the read command's executable when it is not an executable file here, else None."""
    try:
        words = shlex.split(environ.get(command_env, ""))
    except ValueError:
        return None
    if not words:
        return None
    return None if _executable(words[0]) else words[0]


@dataclass(frozen=True)
class ResolvedReadCommand:
    """The environment a read is built from, and the declared executable that no fallback replaced."""

    environ: Mapping[str, str]
    absent: str | None


def resolve_read_command(
    command_env: str, environ: Mapping[str, str]
) -> ResolvedReadCommand:
    """The read command with an absent executable replaced by the registry root's dispatch venv copy of it.

    The copy is ``$OMNI_HOME/.onex-dispatch-venv/bin/<name of the declared executable>`` and is used only when it is an
    executable file; otherwise the environment is unchanged and ``absent`` names the declared path.
    """
    absent = read_command_binary_absent(command_env, environ)
    if absent is None:
        return ResolvedReadCommand(environ, None)
    home = environ.get("OMNI_HOME", "").strip()
    if home:
        candidate = str(Path(home) / DISPATCH_VENV_BIN / Path(absent).name)
        if _executable(candidate):
            words = shlex.split(environ[command_env])
            words[0] = candidate
            return ResolvedReadCommand(
                {**environ, command_env: shlex.join(words)}, None
            )
    return ResolvedReadCommand(environ, absent)
