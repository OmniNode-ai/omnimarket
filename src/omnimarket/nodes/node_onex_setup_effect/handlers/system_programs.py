# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the onex TUI hands to programs of this computer: a page to the browser, and a
text to the clipboard (OMN-26620 AC213, AC219).

Such a program never gets this terminal. What it printed would stand in the middle of the
TUI, and a browser prints much.
"""

from __future__ import annotations

import platform
import subprocess
import sys
from importlib.metadata import metadata
from typing import Final

from omnimarket.handlers.adapter_terminal_environment import (
    over_ssh,
    terminal_environment,
)
from omnimarket.nodes.node_onex_sign_in_effect.cli import browser_can_open

__all__ = ["copy_text", "issue_page", "open_page", "system_name"]

#: How long a program gets to say whether it did its part, in seconds.
_PATIENCE: Final = 3.0


def open_page(address: str) -> bool:
    """Have the browser open ``address``. False where none can: over ssh, or without a
    screen or a browser."""
    if not browser_can_open(
        no_browser=False, environ=terminal_environment(), platform=sys.platform
    ):
        return False
    program = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        browser = subprocess.Popen(
            [program, address],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # ctrl+c in onex does not close it
        )
    except OSError:
        return False
    try:
        return browser.wait(_PATIENCE) == 0
    except subprocess.TimeoutExpired:  # it was not open yet, and is now
        return True


def system_name() -> str:
    """This computer's system as its maker names it, with the version. The name of its
    kernel is left out: whoever built that can have put any name in it."""
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    if sys.platform != "linux":
        return f"{platform.system()} {platform.release()}"
    try:
        return platform.freedesktop_os_release()["PRETTY_NAME"]
    except OSError:
        return "Linux"


def _copy_programs() -> list[list[str]]:
    """The programs that put a text on the clipboard, best first. One that has no screen
    of its kind says so at once, and the next is tried."""
    if sys.platform == "darwin":
        return [["pbcopy"]]
    return [
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
    ]


def issue_page() -> str:
    """Where a person writes to us: a new issue in the repository that the installed
    package names as its own."""
    named: list[str] = metadata("omnimarket").get_all("Project-URL", [])
    places = dict(line.split(", ", 1) for line in named)
    return f"{places['Repository']}/issues/new"


def copy_text(text: str) -> bool:
    """Have a program of this computer put ``text`` on its clipboard, and say whether one
    did. Over ssh none does: that clipboard belongs to another computer than the one
    the person sits at, and only their terminal can reach theirs."""
    if over_ssh():
        return False
    # pbcopy reads the bytes it is given as the locale says.
    environ = {k: v for k, v in terminal_environment().items() if k != "LC_ALL"}
    for program in _copy_programs():
        try:
            done = subprocess.run(
                program,
                input=text.encode(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={**environ, "LC_CTYPE": "UTF-8"},
                timeout=_PATIENCE,
                check=False,
                start_new_session=True,  # ctrl+c in onex does not empty the clipboard
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode == 0:
            return True
    return False
