# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read requirements and report which ones hold the ticket open."""

from __future__ import annotations

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    requirements_by_label,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    parse_falsifiers,
)


def read_requirements(description: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (numbers, holds) for the requirements in *description*.

    *numbers* is the tuple of keys of ``requirements_by_label(description)`` in order.
    *holds* has at most one sentence per number, in the order of *numbers*.
    """
    by_label = requirements_by_label(description)
    numbers = tuple(by_label.keys())
    falsifier_labels = {f.label for f in parse_falsifiers(description)}

    holds: list[str] = []
    for number in numbers:
        texts = by_label[number]
        if len(texts) >= 2:
            holds.append(
                f"{number} is open: the ticket states it twice with different words"
            )
        elif number not in falsifier_labels:
            holds.append(
                f"{number} is open: the closer cannot read its words; "
                f"it reads only a checkbox line with AC and a plain number"
            )

    return numbers, tuple(holds)


__all__ = ["read_requirements"]
