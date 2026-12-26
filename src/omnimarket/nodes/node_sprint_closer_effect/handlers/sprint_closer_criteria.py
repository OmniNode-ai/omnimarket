# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The acceptance criteria a ticket labels, read from its checkbox lines."""

from __future__ import annotations

import re

_CRITERION = re.compile(r"^\s*[-*]\s*\[( |x|X)\]\s*\**\s*(AC\d+)\b", re.MULTILINE)


def parse_criteria(description: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """AC labels on checkbox lines, and those ticked. A label repeated in the text counts once."""
    labels: list[str] = []
    ticked: list[str] = []
    for mark, label in _CRITERION.findall(description or ""):
        if label not in labels:
            labels.append(label)
        if mark.lower() == "x" and label not in ticked:
            ticked.append(label)
    return tuple(labels), tuple(ticked)
