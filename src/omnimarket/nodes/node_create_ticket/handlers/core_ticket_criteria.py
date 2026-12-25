# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Edit labelled criterion lines of a ticket description (OMN-26918, OMN-27663).

Pure text. An append alters no existing line, so a bound criterion's own line
keeps its hash. A replace or remove alters only the one line the caller named by
its exact text.
"""

from __future__ import annotations

import re
from typing import Literal

from omnimarket.models.model_ticket_io import CRITERION_LINE_RE

CriteriaStatus = Literal["unchanged", "conflict", "appended"]
LineEditStatus = Literal["unchanged", "conflict", "missing", "replaced", "removed"]

_HEADING_RE = re.compile(r"^#{1,6}\s*acceptance criteria\s*$", re.IGNORECASE)
_ANY_HEADING_RE = re.compile(r"^#{1,6}\s")
_MARK_RE = re.compile(r"^(\s*- )\[[ xX]\]")


def _normalise_mark(text: str) -> str:
    """Replace the checkbox mark with a space, so a ticked box is the same text."""
    return _MARK_RE.sub(r"\1[ ]", text.strip())


def insert_criterion(
    description: str, label: str, line: str
) -> tuple[CriteriaStatus, str]:
    """Return (status, new_description) for appending ``line`` labelled ``label``."""
    label_re = re.compile(rf"^\s*- \[[ xX]\] {re.escape(label)}:")
    lines = description.split("\n")
    existing = [ln for ln in lines if label_re.match(ln)]
    if existing:
        wanted = _normalise_mark(line)
        if any(_normalise_mark(ln) == wanted for ln in existing):
            return "unchanged", description
        return "conflict", description

    heading_idx = next((i for i, ln in enumerate(lines) if _HEADING_RE.match(ln)), -1)
    if heading_idx == -1:
        return (
            "appended",
            f"{description.rstrip()}\n\n## Acceptance criteria\n\n{line}\n",
        )

    section_end = next(
        (
            i
            for i in range(heading_idx + 1, len(lines))
            if _ANY_HEADING_RE.match(lines[i])
        ),
        len(lines),
    )
    last_item = max(
        (i for i in range(heading_idx + 1, section_end) if lines[i].startswith("- [")),
        default=-1,
    )
    if last_item != -1:
        lines.insert(last_item + 1, line)
    else:
        # An empty section: the line goes after the blank line under the heading.
        if heading_idx + 1 < section_end and not lines[heading_idx + 1].strip():
            lines[heading_idx + 2 : heading_idx + 2] = [line, ""]
        else:
            lines[heading_idx + 1 : heading_idx + 1] = ["", line, ""]
    return "appended", "\n".join(lines)


def _label_of(line: str) -> str:
    found = CRITERION_LINE_RE.match(line)
    return found.group("label") if found else ""


def edit_criterion(
    description: str, current: str, replacement: str | None
) -> tuple[LineEditStatus, str]:
    """Replace the line equal to ``current``, or remove it when ``replacement`` is None.

    Exactly one line changes; of identical twins the last one does. A replacement
    that takes a label another line already carries is a conflict. A replace whose
    line is gone while the replacement is present already happened.
    """
    lines = description.split("\n")
    found = [i for i, ln in enumerate(lines) if ln == current]
    if not found:
        done = replacement is not None and replacement in lines
        return ("unchanged" if done else "missing"), description
    index = found[-1]
    if replacement is None:
        del lines[index]
        return "removed", "\n".join(lines)
    if replacement == current:
        return "unchanged", description
    label = _label_of(replacement)
    if label != _label_of(current) and any(_label_of(ln) == label for ln in lines):
        return "conflict", description
    lines[index] = replacement
    return "replaced", "\n".join(lines)
