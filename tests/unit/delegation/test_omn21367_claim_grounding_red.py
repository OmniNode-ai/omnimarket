# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""A source row reading RED grounds a "failed" claim about the same thing (OMN-21367).

The source rows are the shapes the ticket names (``ci=RED``, a Red check line,
``state red``). The negative controls prove that a green row, and a word that
merely starts with "red", ground nothing.
"""

from __future__ import annotations

import pytest

from omnimarket.delegation.content_grounding import (
    evaluate_claim_grounding,
    resolve_claim_grounding_policy,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_claim_grounding import (
    ModelClaimGroundingVerdict,
)

pytestmark = pytest.mark.unit

_PR = "widgets#1216"


def _verdict(content: str, source: str) -> ModelClaimGroundingVerdict:
    return evaluate_claim_grounding(
        content=content,
        grounding_source=source,
        policy=resolve_claim_grounding_policy(),
    )


@pytest.mark.parametrize(
    "row",
    [
        f"PR {_PR} head=a1b2c3d4 ci=RED",
        f"PR {_PR} head=a1b2c3d4 ci=red",
        f"PR {_PR}: Red check validate-plugin",
        f"PR {_PR}: Red checks: validator-tests (2/4)",
        f"PR {_PR} state red",
        f"PR {_PR} state=RED",
    ],
)
@pytest.mark.parametrize("word", ["failed", "failing"])
def test_claim_grounding_red_is_failed(row: str, word: str) -> None:
    verdict = _verdict(f"PR {_PR} CI {word}.", row)

    assert verdict.checked_count == 1
    assert verdict.ungrounded == ()


@pytest.mark.parametrize("anchor", ["a1b2c3d4", "39892594879"])
def test_claim_grounding_red_is_failed_for_head_and_run(anchor: str) -> None:
    verdict = _verdict(f"Run {anchor} failed.", f"row {anchor} ci=RED")

    assert verdict.checked_count == 1
    assert verdict.ungrounded == ()


@pytest.mark.parametrize(
    "row",
    [
        f"PR {_PR} head=a1b2c3d4 ci=GREEN",
        f"PR {_PR} state reduced to draft",
        f"PR {_PR} state redeployed",
        f"PR {_PR} ci=redacted",
    ],
)
def test_claim_grounding_green_not_failed(row: str) -> None:
    verdict = _verdict(f"PR {_PR} CI failed.", row)

    assert [u.group for u in verdict.ungrounded] == ["failed"]


def test_claim_grounding_green_not_failed_red_row_of_another_pr() -> None:
    source = f"PR {_PR} ci=GREEN\nPR widgets#9999 ci=RED"

    verdict = _verdict(f"PR {_PR} CI failed.", source)

    assert [u.anchor for u in verdict.ungrounded] == [_PR]
