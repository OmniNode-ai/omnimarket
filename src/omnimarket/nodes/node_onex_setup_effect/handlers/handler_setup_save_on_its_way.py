# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A yes in the middle of a test begins a save, which Esc must not stop (OMN-28737)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_onex_setup_effect.cli_feedback import SlowJob
from omnimarket.nodes.node_onex_setup_effect.cli_shell import say

__all__ = ["HandlerSetupSaveOnItsWay", "ProtocolStoppablePage"]


class ProtocolStoppablePage(Protocol):
    """A tab of the TUI while an action runs on it."""

    #: Whether Esc may stop the action.
    stoppable: bool
    #: Its chip.
    slow: SlowJob


class HandlerSetupSaveOnItsWay:
    """For one action: what its chip said before the yes is kept, to be said again."""

    def __init__(self) -> None:
        self._before = ""

    def handle(self, page: ProtocolStoppablePage, on: bool) -> None:
        """``on``: from now Esc says that onex still works, and the chip no longer offers
        it. Off again: nothing was sent, so Esc stops the action as before."""
        page.stoppable = not on
        if on:
            self._before, page.slow.caption = page.slow.caption, say("job_saving")
        else:
            page.slow.caption = self._before
