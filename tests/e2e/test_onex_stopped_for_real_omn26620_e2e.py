# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A real ``/update`` is stopped, and a second installation really starts (OMN-26620 AC228).

The real onex TUI in a terminal of its own, the real ``onex update``, the rendered installer
and the real uv, with a slow package index on this computer. The release brings onex's own
list of files, as it does for a person. The other tests of AC228 stop ``/update`` with a
stand-in for the updater, and hold uv's lock where a second installation would run.

Failure modes, listed before the code:
  R1  esc or ctrl+c reaches the window, and the load goes on behind it.
  R2  the key ends onex itself, and not only the update.
  R3  the stopped update has taken away the onex that works, or left something behind.
  R4  nothing says which onex is installed now.
  R5  the second installation did not run while the first one did, so the test shows nothing.
  R6  while both run there is a moment without an onex, or with half of one.
  R7  both give up, or the end is not the new onex, or uv does not know it.
"""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    PYTHON,
)
from tests.e2e.test_onex_installer_menu_omn26620_a34 import Terminal
from tests.e2e.test_onex_update_exact_parts_omn26620_a34 import (
    _CHANGED,
    _LARGE,
    _publish,
    _update,
    machine,
)
from tests.e2e.test_onex_update_keeps_onex_omn26620_e2e import (
    NEW,
    OLD,
    Machine,
    _python,
    _until,
)
from tests.e2e.test_update_in_a_terminal_omn26620_a34_e2e import Person

__all__ = ["machine", "pytestmark"]

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(300)]

#: The part that changes takes ten seconds: time to press a key, or to start another one.
_SLOW = _LARGE // 10


def _in_the_middle(machine: Machine) -> bool:
    return _LARGE // 4 < machine.index.sent[_CHANGED] < _LARGE


def _installed_with(machine: Machine, python: str) -> None:
    """The old onex, on this interpreter and no other."""
    machine.uv("tool", "uninstall", "omninode-onex")
    machine.install(python)
    folder = str(Path(python).parent)
    assert f"home = {folder}\n" in (machine.live / "pyvenv.cfg").read_text()
    machine.index.asked.clear()
    machine.index.sent.clear()


@pytest.mark.parametrize("python", ["the same", "another"])
@pytest.mark.parametrize(("key", "sent"), [("esc", "\x1b"), ("ctrl+c", "\x03")])
def test_ac228_a_real_update_in_the_window_is_stopped(
    machine: Machine, key: str, sent: str, python: str
) -> None:
    """R1 to R4."""
    _installed_with(
        machine, machine.another_python() if python == "another" else _python(PYTHON)
    )
    _publish(machine.index, NEW)
    machine.index.rate = _SLOW
    person = Person(machine)
    try:
        person.terminal.press("/update\r")
        person.chooses("Update now")
        assert _until(lambda: _in_the_middle(machine))
        assert machine.onex() == f"onex {OLD}", "while the new one is on its way"
        person.terminal.press(sent)
        shown = person.terminal.wait(f"onex {OLD} is still installed.")
        assert "The update was stopped." in shown
        # The index sees with its next pieces that nobody takes them any more.
        assert _until(lambda: machine.index.at_work == 0, 3), "the load goes on"
        arrived = machine.index.sent[_CHANGED]
        assert arrived < _LARGE, f"all was loaded before {key}"
        time.sleep(1.5)
        assert machine.index.sent[_CHANGED] == arrived, "the load goes on"
        assert person.terminal._run.poll() is None, f"{key} ended onex"
        assert machine.onex() == f"onex {OLD}"
        person.terminal.quit()
    finally:
        person.terminal.close()
    assert machine.onex() == f"onex {OLD}"
    assert machine.leftovers() == []


class _Installation:
    """``onex update`` or the install line, started for real."""

    def __init__(self, machine: Machine, way: str) -> None:
        self._line: Terminal | None = None
        self._said = ""
        if way == "the install line":
            self._line = Terminal(machine, "-y")
            self.run: subprocess.Popen[str] | subprocess.Popen[bytes] = self._line.run
        else:
            self.run = _update(machine)
        self.way = way

    def runs(self) -> bool:
        if self._line:
            self._line.raw()  # a terminal reads all the time
        return self.run.poll() is None

    def end(self) -> tuple[int, str]:
        if self._line:
            return self._line.end(), self._line.said()
        said, _ = self.run.communicate(timeout=90)
        return self.run.returncode, " ".join(str(said).split())

    def close(self) -> None:
        if self._line:
            self._line.close()
        elif self.run.poll() is None:
            self.run.kill()
            self.run.wait(20)


def _asked_all_the_time(machine: Machine) -> tuple[list[str], Callable[[], None]]:
    """What onex answers, again and again, until the function that comes back is called."""
    answers: list[str] = []
    over = threading.Event()

    def ask() -> None:
        while not over.is_set():
            answers.append(machine.onex())

    asking = threading.Thread(target=ask)
    asking.start()

    def end() -> None:
        over.set()
        asking.join()

    return answers, end


@pytest.mark.parametrize(
    ("first", "second"),
    [("onex update", "the install line"), ("the install line", "onex update")],
)
def test_ac228_a_second_installation_really_starts_meanwhile(
    machine: Machine, first: str, second: str
) -> None:
    """R5 to R7, and nothing is left behind (R3)."""
    machine.env.pop("UV_DEFAULT_INDEX")  # with it the installer would not use the list
    _publish(machine.index, NEW)
    machine.index.rate = _SLOW
    started: list[_Installation] = []
    answers, no_more = _asked_all_the_time(machine)
    try:
        started.append(_Installation(machine, first))
        assert _until(lambda: started[0].runs() and _in_the_middle(machine))
        before = len(machine.index.asked)
        started.append(_Installation(machine, second))
        assert _until(
            lambda: (
                all(one.runs() for one in started) and len(machine.index.asked) > before
            )
        ), "the second one asked the index for nothing"
        assert _in_the_middle(machine), "the first one had loaded everything already"
        assert machine.onex() == f"onex {OLD}"
        machine.index.rate = None
        ends = [one.end() for one in started]
    finally:
        no_more()
        for one in started:
            one.close()
    assert 0 in [code for code, _ in ends], ends
    for code, said in ends:
        assert code == 0 or "nother installation is running" in said, said
    changed = answers.index(f"onex {NEW}")
    assert set(answers[:changed]) == {f"onex {OLD}"}, answers
    assert set(answers[changed:]) == {f"onex {NEW}"}, answers
    assert machine.onex() == f"onex {NEW}"
    assert f"omninode-onex v{NEW}\n- onex\n" in machine.uv("tool", "list")
    assert machine.leftovers() == []
