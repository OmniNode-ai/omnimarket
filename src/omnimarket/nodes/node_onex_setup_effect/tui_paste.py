# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The texts pasted into the tasks of the onex TUI (OMN-26620 AC207).

The prompt is one line, and it kept the first line of a pasted text alone. A text of several
lines now stands in it as a short mark, and goes to the model whole. So does one very long
line, which no program takes as an argument.
"""

from __future__ import annotations

import re

from omnimarket.handlers.task_context import Passage
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

__all__ = ["PastedTexts", "has_mark"]


def has_mark(task: str) -> bool:
    """Whether the mark of a pasted text stands in ``task``, of this onex or another."""
    words = tui_design().pasted
    return any(
        re.search(
            re.escape(form).replace(r"\{count\}", ".+?").replace(r"\{again\}", ".*?"),
            task,
        )
        for form in (words.lines, words.characters)
    )


class PastedTexts:
    """What was pasted since onex started, each text under the mark that stands for it."""

    def __init__(self) -> None:
        self._texts: dict[str, str] = {}

    def stands_for(self, pasted: str) -> str:
        """What the prompt shows for ``pasted``: a line as it is, anything longer as a mark.
        The same text keeps its mark."""
        text = re.sub(r"\r\n?", "\n", pasted).strip("\n")
        words, lines = tui_design().pasted, text.count("\n") + 1
        if lines == 1 and len(text) <= words.line:
            return text
        form, count = (
            (words.lines, lines) if lines > 1 else (words.characters, len(text))
        )
        number = 1
        while True:
            again = words.again.format(number=number) if number > 1 else ""
            mark = form.format(count=f"{count:,}", again=again)
            if self._texts.setdefault(mark, text) == text:
                return mark
            number += 1

    def keep(self, mark: str, text: str) -> None:
        """``mark`` stands for ``text`` again, as before a restart (AC233)."""
        self._texts.setdefault(mark, text)

    def named_in(self, task: str) -> tuple[Passage, ...]:
        """The texts whose marks stand in ``task``, in that order."""
        marks = sorted((mark for mark in self._texts if mark in task), key=task.index)
        return tuple(Passage(self._texts[mark], mark) for mark in marks)

    def beside(self, task: str, at: int, *, left: bool) -> tuple[int, int] | None:
        """Where the mark stands in ``task`` that ends at ``at``, or begins there."""
        for mark in self._texts:
            start = at - len(mark) if left else at
            if start >= 0 and task.startswith(mark, start):
                return start, start + len(mark)
        return None
