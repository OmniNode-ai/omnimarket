# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The files that teach a person's shell the commands of onex (OMN-26620 AC225, AC235).

The installer adds one when a person asks for it. Another onex has other commands, so every
update writes what is there again, and onex uninstall takes it away. What a person wrote is
not touched.

Standard library only: the installer carries this text and runs it.
"""

from __future__ import annotations

import contextlib
import subprocess
from collections.abc import Mapping
from pathlib import Path

__all__ = ["added_completion", "renew_completion"]

#: How the file for fish begins. It lies among those of the person.
_OURS = "# Tab finishes onex's commands"


def added_completion(home: Path, environment: Mapping[str, str]) -> dict[str, Path]:
    """Those that are there, each with the name of its shell."""
    settings = environment.get("XDG_CONFIG_HOME")
    found = {shell: home / ".onex" / f"completion.{shell}" for shell in ("bash", "zsh")}
    fish = Path(settings or home / ".config") / "fish" / "completions" / "onex.fish"
    with contextlib.suppress(OSError, UnicodeDecodeError):
        if fish.read_text(encoding="utf-8").startswith(_OURS):
            found["fish"] = fish
    return {shell: file for shell, file in found.items() if file.is_file()}


def renew_completion(onex: Path, files: Mapping[str, Path], seconds: float) -> None:
    """Let this onex write them again. Where it cannot, the file stays as it is."""
    for shell, file in files.items():
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            said = subprocess.run(
                [str(onex), "completion", shell],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=seconds,
                check=True,
            ).stdout
            if said:
                file.write_bytes(said)
