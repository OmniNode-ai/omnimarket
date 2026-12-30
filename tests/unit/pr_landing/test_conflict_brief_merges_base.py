# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28075 AC6: a conflict brief tells the worker to merge the base, never rebase.

Some repositories refuse a non-fast-forward push, so a rebased head is rejected.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingBriefClass,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    BRIEF_INSTRUCTIONS,
)

pytestmark = pytest.mark.unit

CONFLICT_CLASSES = (
    EnumLandingBriefClass.CONFLICT_MECHANICAL,
    EnumLandingBriefClass.CONFLICT_SUBSTANTIVE,
)


@pytest.mark.parametrize("brief_class", CONFLICT_CLASSES)
def test_conflict_brief_merges_the_base_and_pushes_a_fast_forward(
    brief_class: EnumLandingBriefClass,
) -> None:
    text = BRIEF_INSTRUCTIONS[brief_class]

    assert "Merge the base into the head, never rebase" in text
    assert "commit the merge" in text
    assert "push a plain fast-forward" in text


@pytest.mark.parametrize("brief_class", CONFLICT_CLASSES)
def test_conflict_brief_never_asks_for_a_history_rewrite(
    brief_class: EnumLandingBriefClass,
) -> None:
    text = BRIEF_INSTRUCTIONS[brief_class].lower()

    assert "rebase onto" not in text
    assert "force" not in text
    assert text.count("rebase") == text.count("never rebase")
