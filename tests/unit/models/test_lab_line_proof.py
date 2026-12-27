# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab proof of one head is read together with its author."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.lab_line_proof import (
    EnumLabProofAnswer,
    ModelLabProofComment,
    ModelLabProofRequest,
)
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    read_lab_proof,
)

pytestmark = pytest.mark.unit

HEAD = "0123456789abcdef0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba9876543210fedcba98"
AUTHOR = "change-author"
PASS = f"Lab: head={HEAD} exit 0"
FAIL = f"Lab: head={HEAD} exit 1"


def ask(
    *comments: tuple[str | None, str],
    body: str = "",
    author: str | None = AUTHOR,
    fork: bool | None = False,
    allowed: tuple[str, ...] = (),
    head: str = HEAD,
) -> Any:
    return read_lab_proof(
        ModelLabProofRequest(
            head=head,
            author=author,
            is_cross_repository=fork,
            body=body,
            comments=tuple(ModelLabProofComment(author=a, body=b) for a, b in comments),
            allowed_logins=allowed,
        )
    )


def test_a_passing_comment_by_the_author_names_the_head() -> None:
    got = ask((AUTHOR, "hello"), (AUTHOR, PASS))
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED
    assert got.decided_by_comment == 1
    assert got.decided_in_body is False


def test_a_passing_body_names_the_head() -> None:
    got = ask(body=PASS)
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED
    assert got.decided_in_body is True
    assert got.decided_by_comment is None


def test_a_comment_by_another_login_gives_no_pass() -> None:
    assert ask(("someone", PASS)).answer is EnumLabProofAnswer.NONE


def test_logins_compare_without_regard_to_case() -> None:
    got = ask(("CHANGE-Author", PASS))
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED


def test_an_allowed_login_counts() -> None:
    got = ask(("Writer", PASS), allowed=("writer",))
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED


@pytest.mark.parametrize("login", [None, "", "   "])
def test_a_missing_or_blank_comment_login_gives_no_pass(login: str | None) -> None:
    got = ask((login, PASS), allowed=("", "  "))
    assert got.answer is EnumLabProofAnswer.NONE


@pytest.mark.parametrize("author", [None, "", "   "])
def test_a_missing_or_blank_change_author_is_unread(author: str | None) -> None:
    got = ask((author, PASS), body=PASS, author=author)
    assert got.answer is EnumLabProofAnswer.UNREAD


def test_an_unknown_fork_state_is_unread() -> None:
    got = ask((AUTHOR, PASS), body=PASS, fork=None)
    assert got.answer is EnumLabProofAnswer.UNREAD


def test_no_text_of_a_change_from_a_fork_counts() -> None:
    got = ask(
        (AUTHOR, PASS), ("writer", PASS), body=PASS, fork=True, allowed=("writer",)
    )
    assert got.answer is EnumLabProofAnswer.NONE


def test_a_line_for_another_head_gives_no_pass() -> None:
    got = ask((AUTHOR, f"Lab: head={OTHER} exit 0"))
    assert got.answer is EnumLabProofAnswer.NAMES_OTHER_HEAD


def test_a_line_for_another_head_changes_nothing() -> None:
    got = ask((AUTHOR, PASS), (AUTHOR, f"Lab: head={OTHER} exit 1"))
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED
    assert got.decided_by_comment == 0


def test_a_pass_followed_by_a_failure_gives_no_pass() -> None:
    got = ask((AUTHOR, PASS), (AUTHOR, FAIL))
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_NOT_PASSED
    assert got.decided_by_comment == 1


def test_a_failure_followed_by_a_pass_passes() -> None:
    got = ask((AUTHOR, FAIL), (AUTHOR, PASS))
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED


def test_the_newest_line_of_one_text_decides() -> None:
    got = ask((AUTHOR, f"{PASS}\n\n{FAIL}"))
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_NOT_PASSED


def test_the_body_is_older_than_every_comment() -> None:
    got = ask((AUTHOR, PASS), body=FAIL)
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED


def test_a_foreign_failure_takes_no_pass_away() -> None:
    got = ask((AUTHOR, PASS), ("someone", FAIL), (None, FAIL))
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED


@pytest.mark.parametrize("length", [7, 9, 40])
def test_a_name_of_seven_to_forty_characters_names_the_head(length: int) -> None:
    got = ask((AUTHOR, f"Lab: head={HEAD[:length]} exit 0"))
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED


@pytest.mark.parametrize("name", [HEAD[:6], HEAD + "0"])
def test_a_name_of_the_wrong_length_names_nothing(name: str) -> None:
    got = ask((AUTHOR, f"Lab: head={name} exit 0"))
    assert got.answer is EnumLabProofAnswer.NONE


def test_a_prefix_of_another_head_does_not_name_this_one() -> None:
    got = ask((AUTHOR, f"Lab: head={HEAD[:8]}f exit 0"))
    assert got.answer is EnumLabProofAnswer.NAMES_OTHER_HEAD


def test_a_line_may_give_several_names() -> None:
    got = ask((AUTHOR, f"Lab: base={OTHER[:9]} head={HEAD[:9]} exit 0"))
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED


def test_the_result_under_the_line_belongs_to_it() -> None:
    got = ask((AUTHOR, f"Lab: head={HEAD}\nexit 0"))
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED


@pytest.mark.parametrize("head", ["", HEAD[:12], HEAD.upper() + "0", "g" * 40])
def test_a_head_that_is_not_forty_hexadecimal_characters_is_unread(head: str) -> None:
    assert ask((AUTHOR, PASS), head=head).answer is EnumLabProofAnswer.UNREAD


def test_the_eligible_texts_are_the_body_and_the_counted_comments() -> None:
    got = ask((AUTHOR, "mine"), ("someone", "theirs"), body="b")
    assert got.eligible_texts == ("b", "mine")
    assert ask((AUTHOR, "mine"), body="b", fork=True).eligible_texts == ()


# The newest eligible line that names the head decides, and it must itself record
# a pass. A line with words the rule does not know records none.

NOT_PASSED = EnumLabProofAnswer.NAMES_HEAD_NOT_PASSED
PASSED_ANSWER = EnumLabProofAnswer.NAMES_HEAD_AND_PASSED

# Results that are no recognised pass.
UNKNOWN_RESULTS = [
    "exited with code 1",
    "exit status 1",
    "exit status=1",
    "exit_status=1",
    "returncode=1",
    "return code 1",
    "returned 1",
    "rc 1",
    "exit-code 1",
    "exit code is 1",
    "did not pass",
    "does not pass",
    "not passed",
    "NOT PASSED",
    "not green",
    "pending",
    "unsuccessful",
    "blocked",
    "could not run",
    "\N{CROSS MARK}",
    "status: handed to the reader",
]


def later(line: str) -> Any:
    """The answer when ``line`` stands in a comment after a passing one."""
    return ask((AUTHOR, PASS), (AUTHOR, line)).answer


@pytest.mark.parametrize("length", [40, 9, 7])
@pytest.mark.parametrize("rest", UNKNOWN_RESULTS)
def test_a_later_head_line_with_an_unknown_result_takes_the_pass(
    rest: str, length: int
) -> None:
    got = ask((AUTHOR, PASS), (AUTHOR, f"Lab: head={HEAD[:length]} {rest}"))
    assert got.answer is NOT_PASSED
    assert got.decided_by_comment == 1


@pytest.mark.parametrize("length", [40, 9, 7])
def test_a_later_line_that_names_the_head_and_says_nothing_takes_the_pass(
    length: int,
) -> None:
    assert later(f"Lab: head={HEAD[:length]}") is NOT_PASSED


@pytest.mark.parametrize(
    "rest",
    [
        "2 errors during collection",
        "rc=1",
        "exit=2",
        "exit_code=137",
        "exited 1",
        "3 failed",
        "the run is red at the merge base",
        "publish refused",
        "timed out",
        "hosted tests still running",
        "0 failed",
        "no errors so far",
        "command=`pytest -k error_path` started",
    ],
)
def test_a_later_head_line_without_a_recorded_pass_takes_the_pass(rest: str) -> None:
    assert later(f"Lab: head={HEAD} {rest}") is NOT_PASSED


def test_a_base_and_head_line_with_a_failed_exit_takes_the_pass() -> None:
    assert later(f"Lab: base=123456789 head={HEAD[:9]} exit 1") is NOT_PASSED


def test_a_head_line_with_no_result_is_the_deciding_line() -> None:
    got = ask((AUTHOR, PASS), (AUTHOR, f"Lab: head={HEAD} status"))
    assert got.answer is NOT_PASSED
    assert got.decided_by_comment == 1


def test_a_head_line_with_no_result_alone_proves_nothing() -> None:
    got = ask((AUTHOR, f"Lab: head={HEAD} status"))
    assert got.answer is NOT_PASSED


@pytest.mark.parametrize("before", [FAIL, f"Lab: head={HEAD} status"])
def test_a_pass_after_a_failed_or_unknown_line_takes_the_head(before: str) -> None:
    assert ask((AUTHOR, before), (AUTHOR, PASS)).answer is PASSED_ANSWER


@pytest.mark.parametrize("login", ["someone", None])
def test_a_foreign_unknown_line_takes_no_pass_away(login: str | None) -> None:
    got = ask((AUTHOR, PASS), (login, f"Lab: head={HEAD} exit status 1"))
    assert got.answer is PASSED_ANSWER
    assert got.decided_by_comment == 0


RED_CONTROL = "Control: the run is red at the merge base"


@pytest.mark.parametrize(
    "comments",
    [[f"{PASS}\n\n{RED_CONTROL}"], [PASS, RED_CONTROL]],
)
def test_a_control_line_apart_from_the_lab_line_takes_nothing(
    comments: list[str],
) -> None:
    got = ask(*((AUTHOR, text) for text in comments))
    assert got.answer is PASSED_ANSWER


def test_a_control_line_directly_under_a_newer_lab_line_takes_the_pass() -> None:
    assert later(f"Lab: head={HEAD} status\n{RED_CONTROL}") is NOT_PASSED


def test_results_after_a_blank_line_are_not_of_the_lab_line() -> None:
    alone = ask((AUTHOR, f"Lab: head={HEAD}\n\nexit 0"))
    assert alone.answer is NOT_PASSED
    assert later(f"{PASS}\n\n3 failed") is PASSED_ANSWER
