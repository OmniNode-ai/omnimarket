# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The speed and the time left that `onex update` shows, compared with the server's (OMN-26620
AC231).

Failure mode: the numbers move and look right, and they are not those of the server.
"""

from __future__ import annotations

import re

from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update
from tests.e2e.test_onex_update_exact_parts_omn26620_a34 import Machine
from tests.e2e.test_onex_update_numbers_omn26620_a34_e2e import (
    NEW,
    _in_a_terminal,
    machine,
    pytestmark,
    slow,
)

__all__ = ["machine", "pytestmark", "slow"]


def test_ac231_the_speed_and_the_time_left_are_those_of_the_server(
    slow: Machine,
) -> None:
    """The server sends 300,000 bytes a second, and each number is compared with it."""
    slow.index.rate = 300_000
    drawn = _in_a_terminal(slow, 100)
    assert slow.onex() == f"onex {NEW}", drawn
    told = [
        (float(there), float(everything), float(speed), int(left))
        for there, everything, speed, left in re.findall(
            r"([\d.]+) of ([\d.]+) MB  ·  ([\d.]+) MB/s  ·  (\d+) seconds? left", drawn
        )
    ]
    assert len(told) >= 5, drawn
    assert 0.2 < max(speed for _, _, speed, _ in told[len(told) // 2 :]) < 0.45, told
    for there, everything, speed, left in told:
        rest = everything - there
        slowest, fastest = max(speed - 0.05, 0.01), speed + 0.05  # one digit is shown
        steps = handler_onex_update._FINISH_SECONDS
        assert rest / fastest + steps - 2 <= left <= rest / slowest + steps + 2, told
