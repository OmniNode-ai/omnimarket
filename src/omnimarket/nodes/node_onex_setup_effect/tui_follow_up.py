# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a follow-up in the onex TUI goes on from (OMN-26620 AC201).

A task goes to the model alone: a provider charges for all that is sent, and an earlier task
about something else misleads the model. One that the person starts with the design's mark
follows the last answer.
"""

from __future__ import annotations

from dataclasses import dataclass

from omnimarket.handlers.task_context import Exchange, TaskContext, with_texts
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

__all__ = ["Sending", "Talk", "asked"]


@dataclass(frozen=True)
class Talk:
    """The last answer with its task, and before it those that it followed itself."""

    answers: tuple[Exchange, ...] = ()
    #: Whether OmniNode Cloud gave them: what is asked here is not told there, nor back.
    cloud: bool = False
    #: The server that gave all of them, or nothing when more than one did.
    answered_at: str = ""

    def refusal(self, task: str, *, cloud: bool) -> str:
        """The words that say why ``task`` cannot follow it, or none when it can."""
        if not self.answers:
            return "follow_up_nothing"
        if not task:
            return "follow_up_empty"
        if self.cloud != cloud:
            return "follow_up_in_cloud" if self.cloud else "follow_up_here"
        return ""


@dataclass(frozen=True)
class Sending:
    """A task as it is sent: its words, what goes along, and the talk it was typed in."""

    task: str
    along: TaskContext
    talk: Talk
    follows: bool

    def answered(self, answer: str, *, cloud: bool, at: str) -> Talk:
        """What a follow-up goes on from once ``at`` gave ``answer``."""
        before = self.talk.answers if self.follows else ()
        same = not before or at == self.talk.answered_at
        now = Exchange(with_texts(self.task, self.along), answer)
        return Talk((*before, now), cloud, at if same else "")


def asked(typed: str) -> tuple[str, bool]:
    """The task in ``typed``, and whether it is a follow-up."""
    mark = tui_design().goes_along.mark
    if typed.startswith(mark):
        return typed.removeprefix(mark).strip(), True
    return typed, False
