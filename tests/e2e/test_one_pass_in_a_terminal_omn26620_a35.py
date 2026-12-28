# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass through the real onex TUI in a real terminal (OMN-26620 AC17).

Failure modes, each found once by a person in a terminal and not by a test:

T1  Esc leaves the "/" in the prompt, so the next command reads "//doctor" and is refused
T2  the rows of /doctor stand in one line, or its columns are missing
T3  the models of a provider have no column names, or not these three
T4  the Dashboard page says nothing about the state of the dashboard
T5  the line at the bottom is cut off
T6  "exit" goes to a model as a task
"""

from __future__ import annotations

import re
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


def test_ac17_one_pass_in_a_terminal(
    machine: _Machine, model: Callable[..., _Model]
) -> None:
    asked = model()
    machine.add(asked)
    asked.asked.clear()  # it was asked when it was added
    onex = OnexTerminal(machine)
    try:
        onex.wait("ctrl+c quit")  # T5
        onex.press("/")
        onex.wait("check your setup")
        onex.press("\x1b")
        onex.wait("Ask onex to delegate a task")  # T1: the prompt is empty again
        onex.press("/doctor\r")
        checked = onex.wait("Python version")  # T2: a row with its columns
        assert re.search(r"✓ ok {2,}Python version", checked), checked[-2000:]
        assert "Setup check" in checked
        onex.press("/config\r")
        onex.wait("enter models")  # a provider is marked: the list has been read
        onex.press("\r")
        models = onex.wait("Out $/1M")  # T3
        assert re.search(r"Context +In \$/1M +Out \$/1M", models), models[-2000:]
        onex.press("\x1b")
        onex.wait("Your providers")
        onex.press("\x1b")
        onex.wait("Ask onex to delegate a task")
        onex.press("/dashboard\r")
        assert "Local dashboard" in onex.wait("Stopped")  # T4
        onex.press("\x1b")
        onex.wait("Ask onex to delegate a task")
        onex.press("exit\r")
        onex.ended(30)
    finally:
        onex.close()
    assert not [one for one in asked.asked if "exit" in str(one.get("messages"))]  # T6
