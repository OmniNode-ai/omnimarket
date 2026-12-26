# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How far a load is, in the same plain words in the window /update and in onex update
(OMN-26620 AC231)."""

from __future__ import annotations

from omnimarket.handlers.cli_failure import say
from omnimarket.models.onex_update import ModelOnexUpdateStep

__all__ = ["arrived", "size_of", "time_left", "time_of"]

_UNITS = {"KB": 10**3, "MB": 10**6, "GB": 10**9}


def size_of(size: float) -> str:
    """``33 MB``, or ``52 KB`` for what a slow line brings in a second."""
    # The onex TUI reads this module when it starts, and most people update later.
    from omnimarket.handlers.exact_environment import megabytes

    return megabytes(size)


def time_of(seconds: float) -> str:
    """``1 second``, ``40 seconds``, ``19 minutes``."""
    whole, unit = max(1, round(seconds)), "second"
    if seconds >= 60:
        whole, unit = round(seconds / 60), "minute"
    return f"{whole} {unit}" if whole == 1 else f"{whole} {unit}s"


def arrived(step: ModelOnexUpdateStep) -> str:
    """``21 of 33 MB``: both in the unit of the whole."""
    everything = size_of(step.everything)
    number, unit = everything.split()
    decimals = len(number.partition(".")[2])
    there = f"{step.there / _UNITS[unit]:.{decimals}f}"
    return say("update_loaded", there=there, everything=everything)


def time_left(seconds: float) -> str:
    """``3 seconds left``, or ``about 19 minutes left``."""
    name = "update_left" if seconds < 60 else "update_left_about"
    return say(name, time=time_of(seconds))
