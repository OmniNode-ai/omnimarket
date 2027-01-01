# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A real ``/update`` is stopped, and a second installation really starts (OMN-26620 AC228).

The real onex TUI in a terminal of its own, the real ``onex update``, the rendered installer
and the real uv, with a slow package index on this computer. The other tests of AC228 stop
``/update`` with a stand-in for the updater, and hold uv's lock where a second installation
would run.

An update loads in one of two ways, and both are stopped here. A release brings the list of
its files: then onex loads them itself, and uv only puts them together. Without that list, or
with an index of the person's own, uv loads them. In both ways the key is pressed while the
real uv is seen at work, and with the list once more while onex still loads.

Failure modes, listed before the code:
  R1  esc or ctrl+c reaches the window, and the load goes on behind it, in onex or in uv.
  R2  the key ends onex itself, and not only the update.
  R3  the stopped update has taken away the onex that works, or left something behind.
  R4  nothing says which onex is installed now.
  R5  the second installation did not run while the first one did, so the test shows nothing.
  R6  while both run, onex does not answer for some time.
  R7  both give up, or the end is not the new onex, or uv does not know it.

Not seen here: that the change itself is a single step, and that the second one waits for uv's
lock. The other tests of AC228 hold the lock and stop at the change on purpose.
"""

from __future__ import annotations

import contextlib
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

import psutil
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
    _PARTS,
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

#: Seconds. The onex of these tests answers in a small part of one.
_HANGS = 5


def _in_the_middle(machine: Machine) -> bool:
    return _LARGE // 4 < machine.index.sent[_CHANGED] < _LARGE


def _uv_at_work(machine: Machine) -> list[str]:
    """What each uv does that works in the home of this test, whoever has started it."""
    found = []
    for one in psutil.process_iter():
        with contextlib.suppress(psutil.Error):
            if one.name() == "uv" and one.environ().get("HOME") == str(machine.home):
                found.append(" ".join(one.cmdline()[1:]))
    return found


def _publish_many_files(machine: Machine, patch: pytest.MonkeyPatch) -> None:
    """A new version that uv needs more than a second to put together."""
    many = {f"omnimarket/many/{n // 500}/{n}.txt": str(n) for n in range(40_000)}
    patch.setattr(f"{_publish.__module__}._PARTS", {**_PARTS, **many})
    _publish(machine.index, NEW)


def _an_index_of_ones_own(machine: Machine) -> None:
    """uv reads the index of this test, as with a person's own settings."""
    settings = machine.home / ".config/uv/uv.toml"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        f'[[index]]\nurl = "{machine.index.url}/simple"\ndefault = true\n'
    )


def _installed_with(machine: Machine, python: str) -> None:
    """The old onex, on this interpreter and no other."""
    machine.uv("tool", "uninstall", "omninode-onex")
    machine.install(python)
    folder = str(Path(python).parent)
    assert f"home = {folder}\n" in (machine.live / "pyvenv.cfg").read_text()
    machine.index.asked.clear()
    machine.index.sent.clear()


def _leaves(person: Person) -> None:
    person.terminal.press("\x03")  # closes the window
    time.sleep(1)
    person.terminal.press("\x03")
    person.terminal.ended(30)


@pytest.mark.parametrize(
    ("loads", "key", "python"),
    [
        ("uv", "esc", "the same"),
        ("uv", "esc", "another"),
        ("uv", "ctrl+c", "the same"),
        ("uv", "ctrl+c", "another"),
        ("onex", "esc", "another"),
        ("onex", "ctrl+c", "the same"),
    ],
)
def test_ac228_a_real_update_in_the_window_is_stopped(
    machine: Machine, loads: str, key: str, python: str
) -> None:
    """R1 to R4."""
    _installed_with(
        machine, machine.another_python() if python == "another" else _python(PYTHON)
    )
    if loads == "uv":
        _publish(machine.index, NEW, listed="")
        _an_index_of_ones_own(machine)
    else:
        _publish(machine.index, NEW)
    machine.index.rate = _SLOW
    person = Person(machine)
    try:
        person.terminal.press("/update\r")
        person.chooses("Update now")
        assert _until(lambda: _in_the_middle(machine)), machine.index.asked
        at_work = _uv_at_work(machine)
        if loads == "uv":
            assert any(f"omninode-onex=={NEW}" in words for words in at_work), at_work
        else:
            assert at_work == []
        assert machine.onex() == f"onex {OLD}", "while the new one is on its way"
        person.terminal.press("\x1b" if key == "esc" else "\x03")
        shown = person.terminal.wait(f"onex {OLD} is still installed.")
        assert "The update was stopped." in shown
        assert _uv_at_work(machine) == [], "uv goes on"
        # The index sees with its next pieces that nobody takes them any more.
        assert _until(lambda: machine.index.at_work == 0, 3), "the load goes on"
        arrived = machine.index.sent[_CHANGED]
        assert arrived < _LARGE, f"all was loaded before {key}"
        time.sleep(1.5)
        assert machine.index.sent[_CHANGED] == arrived, "the load goes on"
        assert person.terminal._run.poll() is None, f"{key} ended onex"
        assert machine.onex() == f"onex {OLD}"
        _leaves(person)
    finally:
        person.terminal.close()
    assert machine.onex() == f"onex {OLD}"
    assert machine.leftovers() == []


@pytest.mark.parametrize("python", ["the same", "another"])
@pytest.mark.parametrize("key", ["esc", "ctrl+c"])
def test_ac228_a_real_update_is_stopped_while_uv_puts_it_together(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, key: str, python: str
) -> None:
    """R1 to R4, with the list of files: all is loaded, and uv is at work."""
    _installed_with(
        machine, machine.another_python() if python == "another" else _python(PYTHON)
    )
    _publish_many_files(machine, monkeypatch)
    log = machine.home / ".onex/install.log"
    person = Person(machine)
    try:
        person.terminal.press("/update\r")
        person.chooses("Update now")
        seen: list[str] = []

        def puts_together() -> bool:
            seen[:] = [one for one in _uv_at_work(machine) if "--find-links" in one]
            return bool(seen)

        assert _until(puts_together), log.read_text() if log.exists() else "no log"
        person.terminal.press("\x1b" if key == "esc" else "\x03")
        shown = person.terminal.wait(f"onex {OLD} is still installed.")
        assert "The update was stopped." in shown
        assert _uv_at_work(machine) == [], "uv goes on"
        said = log.read_text()
        assert "Installed " not in said, "uv had done all its work"
        # A uv that goes on fails soon, because onex takes its folder away.
        assert "error: " not in said, "uv went on"
        assert person.terminal._run.poll() is None, f"{key} ended onex"
        assert machine.onex() == f"onex {OLD}"
        _leaves(person)
        assert _uv_at_work(machine) == [], "uv goes on"
        assert log.read_text() == said, "uv went on"
    finally:
        person.terminal.close()
    assert not [one for one in machine.index.asked if one.startswith("/simple")]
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

    def words(self) -> str:
        """What it has said, for a test that fails."""
        return self._line.said() if self._line else "" if self.runs() else self.end()[1]

    def close(self) -> None:
        if self._line:
            self._line.close()
        elif self.run.poll() is None:
            self.run.kill()
            self.run.wait(20)


def _asked_all_the_time(machine: Machine) -> tuple[list[str], Callable[[], None]]:
    """What onex answers, again and again, until the function that comes back is called.
    That it cannot be started, or hangs, is an answer too."""
    answers: list[str] = []
    over = threading.Event()

    def ask() -> None:
        while not over.is_set():
            asked = time.monotonic()
            try:
                answers.append(machine.onex())
            except OSError as error:
                answers.append(f"cannot be started: {error}")
            if (took := time.monotonic() - asked) > _HANGS:
                answers.append(f"no answer for {took:.0f} s")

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
    """R5 to R7, and nothing is left behind (R3). Both use the list of files."""
    machine.env.pop("UV_DEFAULT_INDEX")  # with it the installer would not use the list
    _publish(machine.index, NEW)
    machine.index.rate = _SLOW // 2  # both run for some time
    started: list[_Installation] = []
    answers, no_more = _asked_all_the_time(machine)
    try:
        started.append(_Installation(machine, first))
        assert _until(lambda: _in_the_middle(machine) or not started[0].runs()), (
            started[0].words()
        )
        assert started[0].runs(), started[0].words()
        before = len(machine.index.asked)
        started.append(_Installation(machine, second))
        assert _until(
            lambda: (
                all(one.runs() for one in started)
                and any("omninode-onex" in one for one in machine.index.asked[before:])
            )
        ), "the second one asked the index for nothing"
        time.sleep(1.5)
        assert all(one.runs() for one in started), [one.words() for one in started]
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
    assert not [one for one in machine.index.asked if one.startswith("/simple")]
    assert machine.onex() == f"onex {NEW}"
    assert f"omninode-onex v{NEW}\n- onex\n" in machine.uv("tool", "list")
    assert machine.leftovers() == []
