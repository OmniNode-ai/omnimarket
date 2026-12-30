# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Make a check's ``onex`` runnable where no ``onex`` script is installed (OMN-26451).

The distributions a checkout and the verifier are built from declare no ``onex``
script, so the command line is reachable as a module only. A check that calls
``onex`` is rewritten to run that module:

* ``uv run onex ...`` becomes ``uv run python -m ...``, the project's code;
* any other ``onex`` that its own search path does not hold becomes
  ``python -m ...`` when the command chose a ``PATH`` or entered ``uv run``, and
  otherwise the verifier's own interpreter.

The search path is the one the command gives itself (``PATH=...``), else the one
it inherits. Only a word in command position is rewritten. A path that names an
``onex`` file is left as written, and so fails where the file is absent.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from pathlib import Path
from typing import Final

from omnimarket.nodes.node_dod_verify.models.model_onex_command import (
    ModelOnexCommandRequest,
    ModelOnexCommandResult,
)

_MODULE: Final[str] = "-m omnibase_core.cli.cli_commands"
_WORD: Final[str] = r"""(?:"[^"]*"|'[^']*'|[^\s;&|()"'])*"""
_UV_RUN_ONEX: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w./-])(uv\s+run\s+(?:--(?:[\w-]+)?\s+)*)onex(?![\w./-])"
)
# The start of a command: of the string, of a line or list segment, of a ``-c``
# script; then any ``env``/``timeout`` prefix and variable assignments.
_ONEX_COMMAND: Final[re.Pattern[str]] = re.compile(
    r"""((?:^|[;&|(\n]|(?<![\w-])(?:then|do|exec)\s|(?<!\S)-c\s+["'])[ \t]*"""
    r"(?:(?:env|timeout\s+\d+)\s+)?"
    rf"(?:(?:-i|-u\s+\S+|\w+={_WORD})\s+)*)"
    r"onex(?![\w./-])"
)
_OWN_ENVIRONMENT: Final[re.Pattern[str]] = re.compile(r"\bPATH=|\buv\s+run\b")
_OWN_PATH: Final[re.Pattern[str]] = re.compile(rf"(?<!\w)PATH=({_WORD})")


def _expanded(value: str, inherited: str, cwd: str | None) -> str:
    """The directories a ``PATH=`` value names, as far as they can be read here."""
    text = value.replace('"', "").replace("'", "")
    for name, held in (("PATH", inherited), ("PWD", cwd or ".")):
        text = text.replace(f"${{{name}}}", held).replace(f"${name}", held)
    return os.pathsep.join(
        os.path.join(cwd or ".", entry) for entry in text.split(os.pathsep) if entry
    )


class HandlerOnexCommand:
    """Rewrite a check command so its ``onex`` resolves. It holds no state."""

    @staticmethod
    def handle(request: ModelOnexCommandRequest) -> ModelOnexCommandResult:
        command = _UV_RUN_ONEX.sub(rf"\1python {_MODULE}", request.command)
        staged_path = request.staged_path
        inherited = (
            staged_path
            if staged_path is not None
            else os.pathsep.join(os.get_exec_path())
        )
        beside = Path(request.interpreter).parent
        if shutil.which("onex", path=inherited) is None and (beside / "onex").is_file():
            # OMN-26878: a console script beside the verifier's interpreter.
            staged_path = inherited = os.pathsep.join([str(beside), inherited])

        def _rewrite(match: re.Match[str]) -> str:
            own = _OWN_PATH.search(match.group(1))
            search_path = (
                inherited
                if own is None
                else _expanded(own.group(1), inherited, request.cwd)
            )
            if shutil.which("onex", path=search_path) is not None:
                return match.group(0)
            chosen = _OWN_ENVIRONMENT.search(command, 0, match.end(1))
            python = "python" if chosen else shlex.quote(request.interpreter)
            return f"{match.group(1)}{python} {_MODULE}"

        return ModelOnexCommandResult(
            command=_ONEX_COMMAND.sub(_rewrite, command), staged_path=staged_path
        )
