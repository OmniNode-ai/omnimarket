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
        "observed=12 passed (failed=0)",
        "observed=12 passed, failed=0 errors=0. Evidence verified at the head",
        "observed=12 passed; failures=0 errors: 0",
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
        "observed=12 passed failed=0 failed to collect tests/test_x.py",
        "observed=12 passed failed=0 failure in the integration run",
        "observed=12 passed failed=0 failing tests/test_gate.py",
        "observed=12 passed failed=0 failed on head",
        "observed=12 passed; failures: 0 failed: test_gate",
        "observed=12 passed failed=0 failed: test_gate",
        "unit tests passed; integration tests failed: 0 collected",
        "unit tests passed; integration failed: 0 tests ran",
        "unit tests passed; e2e suite fails: 0 tests collected",
        "observed=12 passed; the run failed: 00:41 in setup",
        "observed=12 passed failures=0 errors=3",
        "observed=12 passed failed=0 errors: 2",
        "observed=12 passed, failed=0, errors=10",
        "observed=12 passed failed=0 error=1",
    ],
)
def test_lab_line_nonzero_count_records_no_pass(said: str) -> None:
    assert not load_lab_line_rule().passes(START + said)


@pytest.mark.parametrize(
    "said",
    [
        "observed=12 passed; failed: 0 collected before collection",
        "observed=12 passed; failed=0 failed to collect before the rerun",
    ],
)
def test_lab_line_zero_count_word_behind_zero_fails_the_head(said: str) -> None:
    # The shared rule excuses the clause as wording about the state before the change; the head rule
    # reads the failure word itself, and a zero count excuses no word behind it.
    assert load_lab_line_rule().passes(START + said)
    assert not load_head_lab_line_rule().passes(START + said)


@pytest.mark.parametrize(
    "said",
    [
        "observed=12 passed; errors=2 before the rerun",
        "observed=12 passed failed=0 errors: 3 before collection",
    ],
)
def test_lab_line_nonzero_error_count_fails_the_head(said: str) -> None:
    # The shared rule excuses the clause as wording about the state before the change, so only the head
    # rule's own error count pattern can take the pass away.
    assert load_lab_line_rule().passes(START + said)
    assert not load_head_lab_line_rule().passes(START + said)


def test_lab_line_zero_error_count_keeps_the_head_pass() -> None:
    said = "observed=12 passed; errors=0 before collection"
    assert load_head_lab_line_rule().passes(START + said)
