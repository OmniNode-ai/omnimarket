# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A task in the real onex TUI, and what is left of it: the lines after onex was quit, and
the up key of the next day (OMN-26620 AC221, AC227).

Failure modes:

G1  nothing stands in the terminal once onex has given it back, or it was drawn on the
    screen that went with onex
G5  the way back that is named does not lead there
U1  onex, started again, does not bring the task back with the up key
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.e2e.onex_terminal import OnexTerminal
from tests.e2e.test_answer_in_parts_omn26620_a30 import (
    _Machine,
    _Model,
    machine,
    model,
)

pytestmark = pytest.mark.e2e

__all__ = ["machine", "model", "pytestmark"]

TASK = "Explain the word quokkaberry"
UP = "\x1b[A"


def test_ac221_ac227_a_task_can_be_opened_again(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    """G1, G5, U1."""
    machine.add(model())
    first = OnexTerminal(machine)
    try:
        first.wait("ctrl+c quit")
        first.press(TASK)
        first.wait("quokkaberry")
        first.press("\r")
        first.wait("ctrl+y copy")  # the bottom line once a task is done
        left = first.quit()
    finally:
        first.close()
    said, again, *rest = left.strip().splitlines()
    assert said.startswith("onex: 1 task done · ")
    assert again.startswith("Open it again with /resume in onex, or see all costs with")
    assert not rest

    second = OnexTerminal(machine)
    try:
        second.wait("ctrl+c quit")
        second.press(UP)
        second.wait(TASK)
        second.press("\x15")  # ctrl+u empties the prompt
        second.press("/resume")
        second.wait("go back to a past task")
        second.press("\r")
        second.wait(TASK)
        assert second.quit().strip() == ""  # no task was done this time
    finally:
        second.close()
