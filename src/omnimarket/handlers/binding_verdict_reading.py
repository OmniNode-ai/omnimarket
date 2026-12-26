# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which bindings a head is refused on, read off its recorded binding verdicts (OMN-20497).

Only a verdict on the exact head counts, and each binding is read on its own: its newest verdict
decides it (ties: the later row). An accepting verdict for one binding lifts no other binding's
refusal. No clock and no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable

from omnimarket.models.model_landing_binding_verdict import (
    EnumBindingVerdict,
    ModelLandingBindingVerdictRow,
)


def refused_bindings(
    verdicts: Iterable[ModelLandingBindingVerdictRow], head_sha: str
) -> tuple[str, ...]:
    """The bindings whose newest verdict on ``head_sha`` refuses them."""
    newest: dict[str, ModelLandingBindingVerdictRow] = {}
    for row in verdicts:
        if row.head_sha != head_sha:
            continue
        held = newest.get(row.binding)
        if held is None or row.at >= held.at:
            newest[row.binding] = row
    return tuple(
        sorted(
            binding
            for binding, row in newest.items()
            if row.verdict is EnumBindingVerdict.REFUSED
        )
    )


__all__ = ["refused_bindings"]
