# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ``Lab:`` line that denies its pass, or gives a result code other than zero, records no pass (OMN-28654).

Expected answers are written by hand from the ticket. The wordings are built from the denials, pass words and result
code spellings, so each form is asked before and after the word it governs.
"""

from __future__ import annotations

import pytest

from omnimarket.models.lab_line_proof import (
    EnumLabProofAnswer,
    ModelLabProofRequest,
)
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    read_lab_proof,
)

pytestmark = pytest.mark.unit

H = "abcdef1234567890abcdef1234567890abcdef12"

DENIALS = (
    "not",
    "never",
    "no",
    "did not",
    "does not",
    "didn't",
    "didn\u2019t",
    "cannot",
    "could not",
    "failed to",
    "without",
    "nothing",
    "zero of",
    "0 of 12",
)
PASS_WORDS = ("pass", "passed", "passing", "green", "ok", "success")
CODE_NAMES = (
    "exit status",
    "exit_status",
    "status",
    "return code",
    "returncode",
    "returned",
    "code",
    "rc",
    "exitcode",
)
JOINS = (" ", "=", ": ", " is ", " of ", " with ")


def passed(rest: str) -> bool:
    got = read_lab_proof(
        ModelLabProofRequest(
            head=H,
            author="author",
            is_cross_repository=False,
            body=f"Lab: head={H} {rest}",
        )
    )
    return got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED


DENIED = [
    f"exit 0; tests {denial} {word}"
    for denial in DENIALS
    for word in (*PASS_WORDS, *(w.upper() for w in PASS_WORDS))
]
# "without" after a pass word qualifies the pass ("passed without a warning") and denies nothing.
DENIED_AFTER = [
    f"exit 0; tests {word} {denial}"
    for denial in DENIALS
    if denial not in ("without", "failed to")
    for word in PASS_WORDS
]
DENIED_OTHER = [
    "exit 0; the run ended without passing",
    "exit 0; it failed to ever pass",
    "exit 0; did not: pass",
    "exit 0; the run did not actually pass",
    "exit 0; NOT PASSED",
    "exit 0; tests passed: no",
    "exit 0; success = never",
    "exit 0; the check was never green",
    "exit 0; none of the tests passed",
    "exit 0; 0 passed",
    "exit 0; zero tests passed",
    "PASS: the run did not succeed",
    f"exit 0; head={H} did not pass",
    "exit 0; known good admitted; known good did not pass; known bad refused",
    "exit 0; at the merge base 3 passed; the change does not pass",
]
CODES = [
    line
    for name in CODE_NAMES
    for join in JOINS
    for line in (f"{name}{join}1, 5 passed", f"5 passed, {name}{join}2")
]
CODES_OTHER = [
    "5 passed; the runner returned 1",
    "5 passed; returned 1 on the runner",
    "exit status 1, 5 passed",
    "5 passed, exit code is 1",
    "5 passed; pytest_rc=1",
    "5 passed; exit status was `2`",
    "5 passed; returncode: -9",
    "5 passed; returned with code 3",
    "exit 0; known good admitted; known good status 1; known bad refused",
]
# One line for each earlier repair of real lines in the data: the repair must not let a failure of the head through.
REPAIRS = [
    "exit 0; this head with the merge base tests laid over it: 1 failed",
    "exit 0; merge base with the head tests laid over it: 1 failed and head failed",
    "exit 0; this change's tests failed like the base",
    "exit 0; this head's run failed not the merge base",
    "exit 0; head passed observed=3 failed",
    "exit 0; the source head failed not the merge base",
    "exit 0; head tests failed before the contract edits",
]
RIGHT = [
    "exit 0; merge base 1111111 with the head tests and contract laid over it: 1 failed",
    # shapes of real lines that the comparison over recorded changes showed as lost
    "`pytest tests -p no:randomly`: 18 passed, exit 0",
    "pytest -n 0 -p no:randomly --refuse-skips: 8 passed, exit 0",
    "a root with folders that cannot be removed: observed 325 passed, exit 0",
    "a price list without the model left the test green; exit 0",
    "exit 0; these are tests and no fill pass of the job was run",
    "exit 0; this change binds no criterion: its tests also pass on the merge base",
    "exit 0; the read through the declaration returned 5 hosts",
    "exit 0; this change's tests fail on the merge base",
    "0 failed, 12 passed",
    "12 passed, none skipped",
    "12 passed, exit status 0",
    "exit_status=0; 3 passed",
    "returncode: 0, 12 passed",
    "returned 0; PASS",
    "status=0 and 4 passed",
    "passed without a warning",
    "12 passed with no errors",
    "without retries 12 passed",
    "12 passed not skipped",
    "exit 0; not passed at the merge base; 12 passed",
    "exit 0; did not pass before the change; 12 passed",
    "known good admitted; known bad did not pass; exit 0",
    "known good admitted; known bad exit status 1; exit 0",
    "exit 0; at the merge base exit status 1",
    "exit 0; at the merge base 3 failed and returncode 1",
    "exit 0; base=1111111 status 2 while head passed",
    "exit 0; the bypass passed",
    "rc=0; 12 passed; nothing else changed",
]


@pytest.mark.parametrize("rest", [*DENIED, *DENIED_AFTER, *DENIED_OTHER])
def test_lab_line_head_failure_denied_pass(rest: str) -> None:
    assert not passed(rest)


@pytest.mark.parametrize("rest", [*CODES, *CODES_OTHER])
def test_lab_line_head_failure_result_code(rest: str) -> None:
    assert not passed(rest)


@pytest.mark.parametrize("rest", REPAIRS)
def test_lab_line_head_failure_earlier_repair(rest: str) -> None:
    assert not passed(rest)


@pytest.mark.parametrize("rest", RIGHT)
def test_lab_line_control_red_right_line_stays_a_pass(rest: str) -> None:
    assert passed(rest)
