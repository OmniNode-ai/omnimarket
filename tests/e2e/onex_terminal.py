# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The real onex TUI in a real terminal, for the tests that press its keys (OMN-26620)."""

from __future__ import annotations

import fcntl
import os
import pty
import re
import select
import struct
import subprocess
import termios
import time

from tests.e2e.test_answer_in_parts_omn26620_a30 import _ONEX, _Machine

__all__ = ["OnexTerminal"]

#: What a terminal gets besides letters.
_CONTROL = re.compile(r"\x1b(?:\[[0-9;?<>=]*[ -/]*[@-~]|\][^\x07]*\x07|[ -/]*[0-~])")
#: The TUI gives the terminal its own screen back.
_LEFT = "\x1b[?1049l"


class OnexTerminal:
    """The onex TUI in a terminal of 100x30, and the keys that a person presses."""

    def __init__(self, machine: _Machine) -> None:
        # No sign-in: the first screen was answered with "On this computer".
        (machine.home / ".onex").mkdir(exist_ok=True)
        (machine.home / ".onex" / "sign-in-later").touch()
        self._keys, inside = pty.openpty()
        fcntl.ioctl(inside, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        self._run = subprocess.Popen(
            _ONEX,
            env={**machine._environment, "TERM": "xterm-256color"},
            cwd=machine.home,
            stdin=inside,
            stdout=inside,
            stderr=inside,
            start_new_session=True,
        )
        os.close(inside)

    def _more(self) -> bytes:
        """What was drawn meanwhile; nothing within 0.2 s, or once onex has ended."""
        if not select.select([self._keys], [], [], 0.2)[0]:
            return b""
        try:
            return os.read(self._keys, 65536)
        except OSError:  # Linux says so when the last program has left
            return b""

    def wait(self, words: str, seconds: float = 90) -> None:
        """Until ``words`` were drawn since the last call."""
        until, raw, shown = time.monotonic() + seconds, b"", ""
        while time.monotonic() < until:
            if more := self._more():
                raw += more
                shown = _CONTROL.sub("", raw.decode("utf-8", "ignore"))
                if words in shown:
                    return
        raise AssertionError(f"{words!r} was not drawn: {shown[-3000:]!r}")

    def press(self, keys: str) -> None:
        os.write(self._keys, keys.encode())

    def quit(self) -> str:
        """Press Ctrl+C until onex ends, and give what stands in the terminal then."""
        raw = b""
        for _ in range(3):
            self.press("\x03")
            until = time.monotonic() + 20
            while self._run.poll() is None and time.monotonic() < until:
                raw += self._more()
            if self._run.poll() is not None:
                break
        while more := self._more():
            raw += more
        left = raw.decode("utf-8", "ignore").rpartition(_LEFT)
        return _CONTROL.sub("", left[2]).replace("\r", "") if left[1] else ""

    def close(self) -> None:
        if self._run.poll() is None:
            self._run.kill()
        self._run.wait(10)
        os.close(self._keys)
