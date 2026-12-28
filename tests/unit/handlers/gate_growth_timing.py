# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Prove that the sensitivity gate's time grows in step with its text (OMN-26620).

An absolute limit measures the machine: a busy runner fails it with the gate unchanged.
Two sizes of one text, timed in the same run with the same clock, do not.
"""

from __future__ import annotations

import time

from omnimarket.handlers.prompt_screening.sensitivity_gate import SensitivityGate

SIZE_STEP = 4
"""The large text is this many times the small one."""

RATIO_BOUND = 8.0
"""Linear time gives a ratio near 4 and quadratic time near 16. 8 is halfway between
them in proportion, a factor of two from each, which leaves room for timer noise."""

REPEATS = 3


def assert_time_grows_in_step(small: str, large: str) -> None:
    """Fail when checking ``large`` costs more than its size accounts for.

    The sizes alternate and each keeps its best time, so a slow spell of the machine
    does not fall on one size only. The clock counts this thread's processor time.
    """
    assert len(large) >= 0.9 * SIZE_STEP * len(small)
    best = [float("inf"), float("inf")]
    for _ in range(REPEATS):
        for index, text in enumerate((small, large)):
            started = time.thread_time()
            SensitivityGate().check(text)
            best[index] = min(best[index], time.thread_time() - started)
    assert best[1] < RATIO_BOUND * best[0], (
        f"{len(small)} characters took {best[0]:.4f} s and "
        f"{len(large)} took {best[1]:.4f} s"
    )
