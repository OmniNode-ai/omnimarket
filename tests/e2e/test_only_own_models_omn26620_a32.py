# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The switch of /privacy, pressed in the real onex TUI, and who gets a task then
(OMN-26620 AC220).

The real onex runs in an empty home and in a real terminal. Two stand-in servers note what
they are asked: a model of the person's own, and a provider with a key that is tried first.

Failure modes:

Y5  the window says that no provider gets a task, and one is asked all the same: the rule is
    kept where a task does not look, or a provider that was chosen as the first goes round it
Y6  no own model is there, and the task is sent to the provider instead of being refused
Y11 off, the switch leaves the provider shut out
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable

import pytest

from tests.e2e.onex_terminal import OnexTerminal
from tests.e2e.test_answer_in_parts_omn26620_a30 import (
    _ONEX,
    _Machine,
    _Model,
    machine,
    model,
)

pytestmark = pytest.mark.e2e

__all__ = ["machine", "model", "pytestmark"]

OWN, THEIRS = "own-model", "their-model"
#: What the line above the button of /privacy says once the page has read the rule. The
#: button is drawn before that, without the keys: Enter pressed then is lost.
OFF, ON = "You can keep every task on models", "Only my models is on"


def _tasks(own: _Model) -> int:
    """How many tasks the person's own model got. The onex TUI also asks its server what it
    is and what the model can do: these two questions hold no messages. A provider is asked
    nothing of the kind, so there every request counts."""
    return sum("messages" in asked for asked in own.asked)


def _add_provider(machine: _Machine, one: _Model) -> None:
    """A provider with a key, at an address of its own, that is asked before all others."""
    words = ("openai_compatible", "--url", one.url, "--model", one.name)
    added = subprocess.run(
        [*_ONEX, "models", "add", *words],
        env=machine._environment,
        cwd=machine.home,
        input="the key of this test\n",
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert added.returncode == 0, added.stderr[-2000:]
    first = machine.onex("models", "first", "openai_compatible", one.name)
    assert first.returncode == 0, first.stderr[-2000:]
    one.asked.clear()


def _switch(machine: _Machine, before: str, after: str) -> None:
    """Open the onex TUI, press the button of /privacy, and leave. ``before`` is what the
    page says when its button takes the key."""
    terminal = OnexTerminal(machine)
    try:
        terminal.wait("ctrl+c quit")
        terminal.press("/privacy")
        terminal.wait("what leaves this computer")  # the menu's own words for it
        terminal.press("\r")
        terminal.wait(before)
        terminal.press("\r")
        terminal.wait(after)
        terminal.quit()
    finally:
        terminal.close()


def test_ac220_after_the_switch_no_provider_gets_a_task(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """Y5."""
    own, theirs = model(OWN), model(THEIRS)
    machine.add(own)
    _add_provider(machine, theirs)
    code, _, _ = machine.delegate()
    assert (code, len(theirs.asked), _tasks(own)) == (0, 1, 0), (
        "the provider is not tried first: this test proves nothing"
    )

    theirs.asked.clear()
    _switch(machine, OFF, "Allow cloud models again")
    code, document, _ = machine.delegate()
    assert code == 0
    assert document["result"]["model_name"] == OWN
    assert not theirs.asked
    assert _tasks(own)


def test_ac220_pressed_again_the_switch_lets_the_provider_back(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """Y11."""
    own, theirs = model(OWN), model(THEIRS)
    machine.add(own)
    _add_provider(machine, theirs)
    _switch(machine, OFF, "Allow cloud models again")
    _switch(machine, ON, "Use only my models")
    code, _, _ = machine.delegate()
    assert (code, len(theirs.asked), _tasks(own)) == (0, 1, 0)


def test_ac220_without_an_own_model_the_task_is_refused(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """Y6."""
    theirs = model(THEIRS)
    _add_provider(machine, theirs)
    _switch(machine, OFF, "you have no model of your own")
    code, document, _ = machine.delegate()
    assert code != 0
    assert "MODEL_SCOPE_LEAVES_NO_MODEL" in str(document)
    assert not theirs.asked
