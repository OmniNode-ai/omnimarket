# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A count written as name=number in a Lab line is read by its number (OMN-28654)."""

from __future__ import annotations

import pytest

from omnimarket.models.model_lab_line_rule import load_lab_line_rule
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    load_head_lab_line_rule,
)

pytestmark = pytest.mark.unit

START = f"Lab: head={'a' * 40} host=a lab worker lane=example command=`uv run pytest tests/a.py`, "


@pytest.mark.parametrize(
    "said",
    [
        "observed=12 passed failed=0",
        "observed=passed=12 failed=0 skipped=2",
        "observed=12 passed, failed=0",
        "observed=12 passed; failed: 0",
        "observed=12 passed; failures=0",
        "observed=12 passed; fail = 0; evidence verified at the head",
        "observed=12 passed, 0 failed",
    ],
)
def test_lab_line_zero_count_records_a_pass(said: str) -> None:
    assert load_lab_line_rule().passes(START + said)
    assert load_head_lab_line_rule().passes(START + said)


@pytest.mark.parametrize(
    "said",
    [
        "observed=12 passed failed=1",
        "observed=passed=12 failed=10 skipped=0",
        "observed=passed=12 errors=0 failed=3",
        "observed=passed=12 skipped=0 failures: 2",
        "observed=12 passed; failed=0; integration failed",
        "observed=12 passed; failed=0.5",
        "observed=12 passed; failed=0 errors=0 exit 1",
        "observed=12 passed, 1 failed",
    ],
)
def test_lab_line_nonzero_count_records_no_pass(said: str) -> None:
    assert not load_lab_line_rule().passes(START + said)
