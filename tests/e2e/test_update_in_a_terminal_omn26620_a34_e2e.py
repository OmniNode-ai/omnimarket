# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/update from the key press to the new onex, in a real terminal (OMN-26620 AC232, AC233).

The real onex TUI in a terminal of its own and the real update with the real uv. The package
index is on this computer, and the onex that is installed and updated is a tiny one that says
its version, so the last words in the terminal tell which onex took it over.

Failure modes, listed before the code:
  T1  the files are exchanged while the onex TUI is still open, or not at all after it closed.
  T2  after the restart the old onex starts, or none, or the terminal is left in the TUI's state.
  T3  put off, the new version is not there the next time, or nobody says that it is.
  T4  ctrl+c or a closed terminal in the middle of a load takes away the onex that works, or
      leaves something behind; what had arrived is loaded again.
  T5  between the old onex and the new one the terminal is empty, and nobody knows why.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

import omnimarket
from tests.e2e.onex_terminal import OnexTerminal
from tests.e2e.test_onex_update_exact_parts_omn26620_a34 import (
    _CHANGED,
    _LARGE,
    _ONCE,
    _publish,
    machine,
)
from tests.e2e.test_onex_update_keeps_onex_omn26620_e2e import NEW, OLD, Machine, _until

__all__ = ["machine", "pytestmark"]

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(300)]

#: onex as its launcher starts it, from the source that this test reads. It updates the tiny
#: onex from the index of the test.
_ONEX = """
import sys
from pathlib import Path

source, live, index, launcher = sys.argv[1:]
sys.path.insert(0, source)

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_sign_in_effect.launcher import main
from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update

handler_onex_update.service_endpoint_url = lambda _name: index
updater = handler_onex_update.HandlerOnexUpdate
cli_tui._updater = lambda: updater(tool_env=Path(live))
sys.argv = [launcher]
main()
"""


#: What stands in the terminal after a restart: onex itself, and the tiny new one.
RESTARTED = [
    f"Switching to onex {NEW}. It opens in a few seconds.",
    f"onex {NEW}",
]


class Person:
    """Somebody at a terminal with the onex TUI open."""

    def __init__(self, machine: Machine) -> None:
        environment = {k: v for k, v in machine.env.items() if k != "UV_DEFAULT_INDEX"}
        self.machine = machine
        self.terminal = OnexTerminal(
            SimpleNamespace(home=machine.home, _environment=environment),
            _ONEX,
            str(Path(omnimarket.__file__).parents[1]),
            str(machine.live),
            machine.index.url,
            str(machine.launchers / "onex"),
        )
        self.terminal.wait("ctrl+c quit")

    def chooses(self, first_shown: str) -> None:
        """Press enter once these words are there and were read."""
        self.terminal.wait(first_shown)
        time.sleep(0.8)
        self.terminal.press("\r")

    def ended(self) -> list[str]:
        """The lines in the terminal once onex has ended by itself."""
        return [line for line in self.terminal.ended().splitlines() if line.strip()]


@pytest.fixture
def person(machine: Machine) -> Iterator[Person]:
    _publish(machine.index, NEW)
    machine.index.asked.clear()
    machine.index.sent.clear()
    made = Person(machine)
    yield made
    made.terminal.close()


def test_ac233_the_new_onex_takes_over_the_terminal(person: Person) -> None:
    """T1, T2, T5."""
    person.terminal.press("/update\r")
    person.chooses("Update now")
    person.terminal.wait(f"onex {NEW} is ready.")
    time.sleep(1.5)
    assert person.machine.onex() == f"onex {OLD}", "exchanged under the open TUI"
    person.terminal.press("\r")
    assert person.ended() == RESTARTED
    assert person.machine.onex() == f"onex {NEW}"
    assert person.machine.leftovers() == []


def test_ac233_put_off_the_new_onex_is_there_the_next_time(person: Person) -> None:
    """T1, T3."""
    person.terminal.press("/update\r")
    person.chooses("Update now")
    person.terminal.wait(f"onex {NEW} is ready.")
    time.sleep(0.8)
    person.terminal.press("\x1b")  # later
    person.terminal.wait("it opens next time")
    assert person.machine.onex() == f"onex {OLD}"
    left = person.terminal.quit()
    assert f"onex {NEW} is installed. It opens the next time." in left
    assert person.machine.onex() == f"onex {NEW}"
    assert person.machine.leftovers() == []


@pytest.mark.parametrize("end", ["ctrl+c", "the terminal is closed"])
def test_ac232_the_end_of_onex_ends_the_load_and_the_next_goes_on(
    person: Person, end: str
) -> None:
    """T4."""
    machine = person.machine
    machine.index.rate = 400_000
    person.terminal.press("/update\r")
    person.chooses("Update now")
    assert _until(lambda: machine.index.sent[_CHANGED] > _LARGE // 2)
    if end == "ctrl+c":
        person.terminal.press("\x03")
        person.terminal.wait("are kept for")  # the window tells it, and onex stays open
        person.terminal.quit()
    else:
        person.terminal.hang_up()
    assert _until(lambda: machine.leftovers() == [], 30), machine.leftovers()
    assert machine.onex() == f"onex {OLD}"

    machine.index.rate = None
    again = Person(machine)
    try:
        again.terminal.press("/update\r")
        again.chooses("are here already from the last try")
        again.chooses(f"onex {NEW} is ready.")
        assert again.ended() == RESTARTED
    finally:
        again.terminal.close()
    assert machine.index.sent[_CHANGED] < _ONCE, dict(machine.index.sent)
