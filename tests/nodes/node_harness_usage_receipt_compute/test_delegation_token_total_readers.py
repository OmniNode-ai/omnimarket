# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Readers of the harness delegation metrics take the total from total_tokens."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
ADDS_INPUT_AND_OUTPUT = re.compile(
    r"metrics\.input_tokens\s*\+\s*(?:event\.)?metrics\.output_tokens"
)


def test_delegation_token_total_readers() -> None:
    """No omnimarket reader of harness metrics adds input and output alone."""
    offenders = [
        str(path.relative_to(REPO))
        for path in (REPO / "src/omnimarket").rglob("*.py")
        if ADDS_INPUT_AND_OUTPUT.search(path.read_text())
    ]
    assert offenders == []


def test_delegation_token_total_readers_control_pattern_matches() -> None:
    assert ADDS_INPUT_AND_OUTPUT.search(
        "metrics.input_tokens + metrics.output_tokens == 0"
    )


def test_delegation_token_total_readers_cache_counts_kept_in_total() -> None:
    from omnimarket.models.delegation.wire.model_delegate_skill_response import (
        ModelDelegateSkillResponseMetrics,
    )

    with_cache = ModelDelegateSkillResponseMetrics(
        input_tokens=2, output_tokens=311, total_tokens=19_398
    )
    assert with_cache.total_tokens == 19_398
    legacy = ModelDelegateSkillResponseMetrics(input_tokens=5, output_tokens=7)
    assert legacy.total_tokens == 12
