# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Several lines pasted into the real onex TUI reach the model whole (OMN-26620 AC207).

Failure modes:

P1  the first line end of the paste sends the task
P2  the model gets the first line alone, or the mark without the text
P3  the text is longer than the model takes: onex says that no model could be reached, marks
    the model as not working, or drops what was typed
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.e2e.onex_terminal import OnexTerminal, takes_at_most
from tests.e2e.test_answer_in_parts_omn26620_a30 import (
    _Machine,
    _Model,
    machine,
    model,
)

pytestmark = pytest.mark.e2e

__all__ = ["machine", "model", "pytestmark"]

PASTED = """def shout(word):
    return word.upper()


print(shout("quokkaberry"))"""


def test_ac207_five_pasted_lines_reach_the_model(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """P1, P2: a terminal sends a line end as Enter, with a mark around the paste."""
    asked = model()
    machine.add(asked)
    asked.asked.clear()  # it was asked when it was added
    onex = OnexTerminal(machine)
    try:
        onex.wait("ctrl+c quit")
        onex.press("Explain ")
        onex.press("\x1b[200~" + PASTED.replace("\n", "\r") + "\x1b[201~")
        onex.wait("[pasted 5 lines]")
        onex.press("\r")
        onex.wait("ctrl+y copy")  # the bottom line once a task is done
    finally:
        onex.close()
    # The TUI asks the server about its model as well, without a task.
    (only,) = (one for one in asked.asked if "messages" in one)
    said = only["messages"][-1]["content"]
    assert PASTED in said
    assert "Explain [pasted 5 lines]" in said


def test_ac207_a_paste_that_is_too_long_for_the_model_comes_back(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """P3: the next task goes to the same model."""
    asked = model()
    machine.add(asked)
    takes_at_most(asked, 8_000)
    onex = OnexTerminal(machine)
    try:
        onex.wait("ctrl+c quit")
        onex.press("Explain ")
        onex.press("\x1b[200~" + "a line of a long log\r" * 2_000 + "\x1b[201~")
        onex.wait("[pasted 2,000 lines]")
        onex.press("\r")
        onex.wait("it is too long for your models")
        onex.press("\x15What is two plus two?\r")  # over the text that came back
        onex.wait("ctrl+y copy")
    finally:
        onex.close()
    noted = [*machine.home.rglob("model_tests.json")]
    assert noted, "the positive control: this file holds which model works"
    assert all("failed" not in one.read_text(encoding="utf-8") for one in noted)
