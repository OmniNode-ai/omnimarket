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


# The newest line with a result on the head decides: a pass, or any trace of a
# failure. A line that names the head and states neither is no result.

NOT_PASSED = EnumLabProofAnswer.NAMES_HEAD_NOT_PASSED
PASSED_ANSWER = EnumLabProofAnswer.NAMES_HEAD_AND_PASSED


def later(line: str) -> Any:
    """The answer when ``line`` stands in a comment after a passing one."""
    return ask((AUTHOR, PASS), (AUTHOR, line)).answer


@pytest.mark.parametrize(
    "rest",
    [
        "2 errors during collection",
        "rc=1",
        "exit=2",
        "exit_code=137",
        "exited 1",
        "3 failed",
        "10 failed",
        "3 failed at the merge base",
        "the run is red at the merge base",
        "hosted reds are known",
        "ERROR collecting tests",
        "AssertionError in the second case",
        "one case still failing",
        "publish refused",
        "the job was aborted",
        "the worker crashed",
        "timed out",
        "timed-out after the window",
        "the tree is broken",
        "not proven here",
        "the run was terminated",
        "the process was killed",
        "got SIGKILL",
        "stopped on signal 9",
        "OOMKilled",
        "segmentation fault",
        "fatal: bad object",
        "panic in the worker",
        "Traceback follows",
        "an exception was raised",
        "the run was interrupted",
    ],
)
def test_a_later_line_with_any_trace_of_a_failure_takes_the_pass(rest: str) -> None:
    assert later(f"Lab: head={HEAD} {rest}") is NOT_PASSED


@pytest.mark.parametrize(
    "rest",
    [
        "status: handed to the reader",
        "hosted tests still running",
        "results are pending",
        "0 failed",
        "0 failures and 0 errors so far",
        "no errors so far",
        "the required checks are next",
        "the lane was redeployed and reduced",
        "there is room on the host",
        "command=`pytest -k error_path` started",
    ],
)
def test_a_later_line_with_no_result_takes_nothing_away(rest: str) -> None:
    assert later(f"Lab: head={HEAD} {rest}") is PASSED_ANSWER


def test_a_base_and_head_line_with_a_failed_exit_takes_the_pass() -> None:
    assert later(f"Lab: base=123456789 head={HEAD[:9]} exit 1") is NOT_PASSED


def test_a_line_with_no_result_takes_no_failure_away() -> None:
    got = ask((AUTHOR, FAIL), (AUTHOR, f"Lab: head={HEAD} status"))
    assert got.answer is NOT_PASSED
    assert got.decided_by_comment == 0


def test_a_line_with_no_result_is_not_the_deciding_line() -> None:
    got = ask((AUTHOR, PASS), (AUTHOR, f"Lab: head={HEAD} status"))
    assert got.decided_by_comment == 0


def test_a_head_line_with_no_result_alone_proves_nothing() -> None:
    got = ask((AUTHOR, f"Lab: head={HEAD} status"))
    assert got.answer is NOT_PASSED
    assert got.decided_by_comment is None


def test_a_pass_after_a_failure_takes_the_head() -> None:
    got = ask((AUTHOR, FAIL), (AUTHOR, f"Lab: head={HEAD} status"), (AUTHOR, PASS))
    assert got.answer is PASSED_ANSWER


RED_CONTROL = "Control: the run is red at the merge base"


@pytest.mark.parametrize(
    "comments",
    [
        [f"Lab: head={HEAD} status\n\n{RED_CONTROL}"],
        [f"Lab: head={HEAD} status", RED_CONTROL],
    ],
)
def test_a_control_line_apart_from_the_lab_line_takes_nothing(
    comments: list[str],
) -> None:
    got = ask((AUTHOR, PASS), *((AUTHOR, text) for text in comments))
    assert got.answer is PASSED_ANSWER


def test_a_control_line_directly_under_a_newer_lab_line_takes_the_pass() -> None:
    assert later(f"Lab: head={HEAD} status\n{RED_CONTROL}") is NOT_PASSED


def test_results_after_a_blank_line_are_not_of_the_lab_line() -> None:
    assert later(f"Lab: head={HEAD} status\n\n3 failed") is PASSED_ANSWER
    alone = ask((AUTHOR, f"Lab: head={HEAD}\n\nexit 0"))
    assert alone.answer is NOT_PASSED
