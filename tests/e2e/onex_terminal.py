# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the end-to-end tests of onex share (OMN-26620): the real onex TUI in a real
terminal, for the tests that press its keys, and a model server with a small window."""

from __future__ import annotations

import fcntl
import io
import json
import os
import pty
import re
import select
import struct
import subprocess
import sys
import termios
import time
from types import SimpleNamespace
from typing import Any

from tests.e2e.test_answer_in_parts_omn26620_a30 import _ONEX, _Machine, _Model

__all__ = ["OnexTerminal", "says_it_takes", "takes_at_most"]

#: What a terminal gets besides letters.
_CONTROL = re.compile(r"\x1b(?:\[[0-9;?<>=]*[ -/]*[@-~]|\][^\x07]*\x07|[ -/]*[0-~])")
#: The TUI gives the terminal its own screen back.
_LEFT = "\x1b[?1049l"


def takes_at_most(model: _Model, size: int) -> None:
    """From now on this model server refuses a request of more bytes, in the words of vLLM."""
    handler: Any = model._server.RequestHandlerClass
    answer = handler.do_POST

    def post(self: Any) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= size:
            answer(self)
            return
        model.asked.append(json.loads(self.rfile.read(length)))
        words = "This model's maximum context length is 8192 tokens."
        self._whole({"error": {"message": words, "code": 400}}, 400)

    handler.do_POST = post


def says_it_takes(model: _Model, tokens: int) -> None:
    """From now on this model server has a size, as vLLM does: it names it, counts a text,
    and refuses a task that does not fit together with the answer that is asked for."""
    handler: Any = model._server.RequestHandlerClass
    answer = handler.do_POST

    def get(self: Any) -> None:
        one = {"id": model.name, "max_model_len": tokens}
        self._whole({"object": "list", "data": [one]})

    def post(self: Any) -> None:
        sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        asked = json.loads(sent)
        words = [one["content"].split() for one in asked.get("messages", ())]
        count = sum(map(len, words))
        if self.path == "/tokenize":
            self._whole({"count": count, "max_model_len": tokens})
            return
        if count + asked.get("max_tokens", 0) > tokens:
            model.asked.append(asked)
            refusal = f"This model's maximum context length is {tokens} tokens."
            self._whole({"error": {"message": refusal, "code": 400}}, 400)
            return
        self.rfile = io.BytesIO(sent)
        answer(self)

    handler.do_GET, handler.do_POST = get, post


class OnexTerminal:
    """The onex TUI in a terminal of 100x30, and the keys that a person presses."""

    def __init__(self, machine: _Machine | SimpleNamespace, *program: str) -> None:
        """With program, a text of Python and its arguments start onex in their own way."""
        # No sign-in: the first screen was answered with "On this computer".
        (machine.home / ".onex").mkdir(exist_ok=True)
        (machine.home / ".onex" / "sign-in-later").touch()
        self._keys, inside = pty.openpty()
        fcntl.ioctl(inside, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        self._run = subprocess.Popen(
            [sys.executable, "-c", *program] if program else _ONEX,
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

    def wait(self, words: str, seconds: float = 90) -> str:
        """Until ``words`` were drawn since the last call. Gives all that was drawn since."""
        until, raw, shown = time.monotonic() + seconds, b"", ""
        while time.monotonic() < until:
            if more := self._more():
                raw += more
                shown = _CONTROL.sub("", raw.decode("utf-8", "ignore"))
                if words in shown:
                    return shown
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
        return self._left(raw)

    def ended(self, seconds: float = 90) -> str:
        """Wait until onex has ended by itself, and give what stands in the terminal then."""
        raw, until = b"", time.monotonic() + seconds
        while self._run.poll() is None and time.monotonic() < until:
            raw += self._more()
        assert self._run.poll() is not None, _CONTROL.sub(
            "", raw[-3000:].decode("utf-8", "ignore")
        )
        return self._left(raw)

    def hang_up(self) -> None:
        """Close the terminal's window while onex is open."""
        os.close(self._keys)
        self._keys = os.open(os.devnull, os.O_RDWR)
        self._run.wait(30)

    def _left(self, raw: bytes) -> str:
        while more := self._more():
            raw += more
        left = raw.decode("utf-8", "ignore").rpartition(_LEFT)
        return _CONTROL.sub("", left[2]).replace("\r", "") if left[1] else ""

    def close(self) -> None:
        if self._run.poll() is None:
            self._run.kill()
        self._run.wait(10)
        os.close(self._keys)
