# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ``Lab:`` line whose own words say that the head failed records no pass (OMN-28654).

The excused failures are the red of a red-first proof and the refusal of the known-bad control. Every expected answer
here is written by hand from the ticket's criteria and the agreed rule.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.lab_line_proof import (
    EnumLabProofAnswer,
    ModelLabProofRequest,
)
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    read_lab_proof,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect import (
    runtime_watcher_facts as composer,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts_overlay import (
    ModelWatcherFactsOverlay,
)

pytestmark = pytest.mark.unit

H = "abcdef1234567890abcdef1234567890abcdef12"
S7 = H[:7]
B40 = "abcdef1234567890" + "0" * 24
GOOD = "known good admitted"
BAD = "known bad refused"
OVERLAY = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_pr_landing_watcher_facts_effect"
    / "watcher_facts.overlay.file.example.yaml"
)


def passed(line: str) -> bool:
    """What the gate reads from a pull request body that holds the line."""
    got = read_lab_proof(
        ModelLabProofRequest(
            head=H, author="author", is_cross_repository=False, body=line
        )
    )
    return got.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED


def lab(rest: str) -> str:
    return f"Lab: head={H} {rest}"


HEAD_FAILURES = {
    "ac1_before_collection": "unit tests passed; integration tests failed before collection",
    "ac1_alongside_known_bad": f"known-good passed; head={H} failed alongside known-bad",
    "ac1_base_and_head_exit": f"unit tests passed; base=1111111 head={H} exit 1",
    "ac1_exited": "40 passed, exited 1",
    "ac1_exit_code": "40 passed; exit_code=1",
    "ac1_error_collecting": "40 passed; ERROR collecting tests/test_gate.py",
    "known_bad_and_unit_tests": f"exit 0; {GOOD}; {BAD} and unit tests reported 2 failures",
    "known_bad_exited_without_good": "exit 0; known bad exited 1",
    "exit_leading_zero": "exit 0; exit 01",
    "code_leading_zero_and_change": f"exit 0; {GOOD}; {BAD} and this change exited with code 01",
    "head_failed_before_the_change": f"exit 0; head={H} failed before the change",
    "unit_tests_between_two_base_parts": "exit 0; 3 failed and unit tests failed and 7 passed on the merge base",
    "error_collecting": "exit 0; ERROR collecting tests/test_example.py",
    "one_error_in_collection": "exit 0; 1 error during collection",
    "known_bad_and_head": f"exit 0; {GOOD}; {BAD} and head={H} failed",
    "two_blanks": "exit  code 1; 12 passed",
    "tab": "exit\tcode 1; 12 passed",
    "failed_before_publishing": "exit 0; failed before publishing",
    "head_before_publishing": f"head={H} failed before publishing; 12 passed",
    "exited_code": "12 passed; exited code 1",
    "exited_underscore_code": "12 passed; exited_code=1",
    "exit_dash_code": "12 passed; exit-code=2",
    "exit_colon": "12 passed; exitcode: 2",
    "rc_blank": "12 passed; rc 1",
    "exited_with": "12 passed; exited with 2",
    "exit_with_code": "12 passed; exit with code 10",
    "error_test_path": "12 passed; ERROR tests/unit/test_x.py",
    "error_collecting_beside_base": "exit 0; ERROR collecting tests/test_example.py while base=1111111 passed",
    "passed_at_base_failed_at_head": f"exit 0; passed at base=1111111 but failed at head={H}",
    "base_passed_head_failed_no_join": f"exit 0; base=1111111 passed head={H} failed",
    "name_after_does_not_excuse": "exit 0; 3 failed and base=1111111 passed",
    "one_excused_one_not": "exit 0; 3 failed at the merge base and unit tests failed",
    "no_mark": "exit 0; 12 passed and 1 failed",
    "marks_stay_in_their_clause": "exit 0; 7 passed on the merge base; 1 failed",
    "mark_before_in_another_clause": "exit 0; at the merge base 3 failed; 2 errors",
    "both_marks_no_join": "3 failed at the merge base passed at the head; 12 passed",
    "current_revision": f"exit 0; {GOOD}; {BAD} and the current revision exited with 01",
    "name_of_the_head_beside_base": f"exit 0; base=1234567 {S7} failed",
    "short_head_name_later": f"head={S7}; base=1234567 passed and {S7} failed; exit 0",
    "head_name_seven": f"head={H[:7]} failed while base=1111111 passed; exit 0",
    "head_name_forty": f"head={H} failed while base=1111111 passed; exit 0",
    "head_name_abbreviated": f"exit 0; {S7} failed before the change",
    "head_name_holds_base": "exit 0; head=database-base failed; 12 passed",
    "given_for_both": f"base={H} passed; {S7} failed; exit 0",
    "bare_after_named_subject": "exit 0; at the merge base 3 failed and unit tests broke and 2 errors",
    "and_this_change_was_refused": f"exit 0; {GOOD}; {BAD} failed and this change was refused",
    "head_exit_ten": "exit 0; exited_code=10",
    "known_good_itself_failed": f"exit 0; {GOOD}; known good exited 1; {BAD}",
    "possessive_at_the_head": "exit 0; the head's tests failed",
    "observed_at_the_head": "12 passed observed=3 failed",
    "source_head_without_base": "exit 0; at source head 1111111 2 failed",
    "before_the_edits_at_the_head": f"exit 0; head={H} failed before the contract edits",
    "words_both_marks_no_join": "exit 0; 3 failed at the merge base passed at the head",
    "words_this_change_beside_base": "exit 0; this change failed like the base",
    "words_known_bad_with_change": f"exit 0; {GOOD}; known bad with this change failed",
    # OMN-28654: a bare "before" counts only beside a bare "after" with counts of its own
    "pair_after_failed": "exit 0; 24 failed before and 3 failed after",
    "pair_after_failed_before_passed": "exit 0; 31 passed before and 24 failed after",
    "pair_after_failed_written_first": "exit 0; 24 failed after and 31 passed before",
    "pair_rerun_is_not_the_change": "exit 0; 24 failed before, after a rerun 31 passed",
    "pair_without_counts": "31 passed; failed before and after",
    "pair_after_has_an_object": "24 failed before and 31 passed after a rerun",
    "pair_before_has_an_object": "24 failed before publishing and 31 passed after",
    "pair_nothing_passed_after": "24 failed 7 passed before and 31 skipped after",
    "pair_zero_passed_after": "exit 0; 24 failed before and 0 passed after",
    "pair_failure_with_no_side": "24 failed before and 31 passed after and 2 failed",
    "pair_across_clauses": "exit 0; 24 failed before, 31 passed after",
    "pair_about_this_change": "exit 0; this change 24 failed before and 31 passed after",
    "pair_in_one_part": "exit 0; 24 failed before in the image 31 passed after",
    "pair_after_without_counts": "24 failed 7 passed before and after",
    "pair_before_without_counts": "7 passed; failed before and 31 passed after",
    "pair_mark_is_not_passed_on_to_an_exit": "24 failed before and exit 1 and 31 passed after",
    "pair_mark_is_not_passed_on_to_errors": "31 passed after and 24 failed before and 2 errors",
    "pair_refusal_not_said_as_wanted": "599 passed, exit 0. The file printed the line and exited 65",
}

EXCUSED = {
    "red_first": "exit 0; 3 failed at the merge base",
    "trailing_after": "exit 0; 13 failed and 7 passed on the merge base",
    "trailing_across_two": "exit 0; 13 failed and 2 errors and 7 passed on the merge base",
    "before_the_change": "exit 0; 13 failed and 7 passed before the change",
    "before_this_change": "exit 0; 3 failed before this change",
    "before_the_fix": "exit 0; 3 failed before the fix; 12 passed",
    "before_the_change_beside_pass": "exit 0; 3 failed before the change; 12 passed",
    "before_equals": "exit 0; before=3 failed",
    "on_the_baseline": "exit 0; 13 failed and 7 passed on the baseline",
    "bare_after_base": "exit 0; at the merge base 3 failed and 2 errors",
    "control_beside_good": f"exit 0; {GOOD}; {BAD} and 2 failures",
    "control_one_failure": f"exit 0; {GOOD}; {BAD} and 1 failure",
    "control_failed_and_refused": f"exit 0; {GOOD}; known bad failed and refused",
    "control_and_was_refused": f"exit 0; {GOOD}; known bad failed and was refused",
    "control_exited": f"exit 0; {GOOD}; known bad exited 1",
    "zero_errors": "exit 0; 0 errors during collection",
    "zero_exit_code": "exit 0; base=1111111 exited_code=00",
    "zero_exit_code_alone": "exit 0; exit_code=0",
    "base_first_then_head": f"exit 0; failed at the merge base and passed at head={H}",
    "head_then_base": f"head={H} passed where base=1111111 failed; exit 0",
    "base_passed_comma_head": f"exit 0; base=1111111 failed, head={H} passed",
    "base_failed_head_passed": "exit 0; base failed and head passed",
    "head_passed_base_failed": "head passed and base failed; exit 0",
    "base_name_forty": f"exit 0; base={B40} failed and head={H} passed",
    "base_name_in_another_part": "exit 0; base=1111111 passed and 1111111 failed",
    # the five shapes of real lines that the first comparison over real changes lost
    "possessive_change": "exit 0; merge base with this change's tests fails as required",
    "possessive_head": "exit 0; at merge base 1111111 with only this head's copy of the test file: 2 failed",
    "observed_opens_a_statement": 'observed="merge-base source: check failed; head source: check passed"',
    "source_head_with_base_source": "exit 0; at source head 1111111 with the merge-base handler source 2 failed",
    "before_the_edits": "exit 0; 9 failed before the contract edits and 9 passed after",
    "pair_in_the_image": "exit 0; observed 24 failed 7 passed before and 31 passed after in the image",
    "pair_none_failed_after": "exit 0; 3 failed before and 0 failed after",
    "pair_joined_by_an_arrow": "exit 0; 24 failed before -> 31 passed after",
}


@pytest.mark.parametrize("rest", HEAD_FAILURES.values(), ids=HEAD_FAILURES)
def test_lab_line_head_failure(rest: str) -> None:
    assert not passed(lab(rest))


@pytest.mark.parametrize("rest", EXCUSED.values(), ids=EXCUSED)
def test_lab_line_control_red_stays_excused(rest: str) -> None:
    assert passed(lab(rest))


def test_lab_line_control_red_opening_marker_before_the_first_part() -> None:
    assert passed(f"Lab: 13 failed and 7 passed on the merge base; head={H} exit 0")


@pytest.mark.parametrize(
    ("excused", "about_the_head"),
    [
        ("3 failed at the merge base", f"head={H} 3 failed at the merge base"),
        (f"{GOOD}; {BAD}", f"{GOOD}; {BAD} and head={H} failed"),
    ],
    ids=["red_first", "known_bad"],
)
def test_lab_line_control_red_is_not_excused_about_the_head(
    excused: str, about_the_head: str
) -> None:
    assert passed(lab(f"exit 0; {excused}"))
    assert not passed(lab(f"exit 0; {about_the_head}"))


@pytest.mark.parametrize(
    ("rest", "clause"),
    [
        (
            "599 passed, exit 0. The file printed the line and exited 65",
            "The file printed the line and exited 65",
        ),
        ("exit 0; 3 failed and unit tests broke", "3 failed and unit tests broke"),
    ],
    ids=["second_reading", "shared_rule"],
)
def test_lab_line_head_failure_quotes_the_deciding_clause(
    rest: str, clause: str
) -> None:
    got = read_lab_proof(
        ModelLabProofRequest(
            head=H, author="author", is_cross_repository=False, body=lab(rest)
        )
    )
    assert got.answer is EnumLabProofAnswer.NAMES_HEAD_NOT_PASSED
    assert got.refusing_clause == clause


def test_lab_line_control_red_refusal_written_as_the_message_says_passes() -> None:
    """The words the refusal asks for are words the rule already takes."""
    assert passed(lab("599 passed, exit 0; known good passed; known bad exited 65"))


def test_lab_line_head_failure_takes_an_earlier_pass_away() -> None:
    newest = f"{lab('exit 0')}\n\n{lab('exited with 1')}"
    assert not passed(newest)


@pytest.mark.parametrize("rest", ["3 failed", "exit-code=0; exit 01", "exit 1"])
def test_lab_line_head_failure_leaves_a_refused_line_refused(rest: str) -> None:
    assert not passed(lab(rest))


def test_lab_line_head_failure_is_held_by_the_watcher_facts_composer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second reader of the rule: the node's one pass is handed the same rule."""
    handed: dict[str, Any] = {}

    class Captured(composer.HandlerPrLandingWatcherFacts):
        def __init__(self, **kwargs: Any) -> None:
            handed.update(kwargs)
            super().__init__(**kwargs)

    monkeypatch.setattr(composer, "HandlerPrLandingWatcherFacts", Captured)
    raw = yaml.safe_load(OVERLAY.read_text(encoding="utf-8"))
    raw.update(
        watcher_state_path=str(tmp_path / "state.json"),
        facts_path=str(tmp_path / "facts.json"),
        emission_journal=str(tmp_path / "journal.jsonl"),
    )
    composer.run_once(ModelWatcherFactsOverlay.model_validate(raw))
    rule = handed["lab_rule"]
    assert not rule.passes(lab("exit 0; exit_code=1"))
    assert rule.passes(lab("exit 0; 3 failed at the merge base"))


B = "1234567890abcdef1234567890abcdef12345678"
# A second commit that shares its first seven characters with the head.
TWIN = S7 + "0" * 33


def about(base: str, token: str) -> str:
    """A failed clause that today's rule excuses, so only the name in it says whose it is."""
    return lab(f"exit 0; base={base} passed; {token} failed before publishing")


@pytest.mark.parametrize(
    ("base", "token"),
    [
        (B, B[:7]),
        (B, B[:8]),
        (B, B),
        (B, B[:7].upper()),
        (B.upper(), B[:7]),
        (B[:7], B),
        (B[:8], B),
        (TWIN, TWIN[:8]),
    ],
    ids=[
        "seven",
        "eight",
        "forty",
        "capital_token",
        "capital_given",
        "given_seven",
        "given_eight",
        "apart_from_the_head_at_eight",
    ],
)
def test_lab_line_control_red_commit_name_length_names_the_base(
    base: str, token: str
) -> None:
    assert passed(about(base, token))


@pytest.mark.parametrize(
    ("base", "token"),
    [
        (B, B[:6]),
        (B[:6], B),
        (B, f"{B}f"),
        (f"{B}f", B[:7]),
        (TWIN, S7),
    ],
    ids=[
        "six",
        "given_six",
        "forty_one",
        "given_forty_one",
        "prefix_of_two_heads",
    ],
)
def test_lab_line_head_failure_commit_name_length_names_no_base(
    base: str, token: str
) -> None:
    assert not passed(about(base, token))


@pytest.mark.parametrize(
    "token",
    [H[:7], H[:8], H, H[:7].upper(), f"{H}f"],
    ids=["seven", "eight", "forty", "capitals", "forty_one"],
)
def test_lab_line_head_failure_commit_name_length_names_the_head(token: str) -> None:
    assert not passed(lab(f"exit 0; {token} failed at the merge base"))


def test_lab_line_control_red_commit_name_length_six_is_not_the_head() -> None:
    assert passed(lab(f"exit 0; {H[:6]} failed at the merge base"))


@pytest.mark.parametrize(
    ("name", "names_the_head"),
    [
        (H[:1], False),
        (H[:6], False),
        (H[:7], True),
        (H[:8], True),
        (H, True),
        (H.upper(), True),
        (f"{H}f", False),
    ],
    ids=["one", "six", "seven", "eight", "forty", "capitals", "forty_one"],
)
def test_lab_line_head_failure_commit_name_length_of_the_lab_line(
    name: str, names_the_head: bool
) -> None:
    """A line proves the head only by a name of seven to forty characters."""
    assert passed(f"Lab: head={name} exit 0") is names_the_head


# The leading ``head=<sha>`` cell names what the whole line is about. It is a clause of its own and marks nothing
# behind it; the same cell later in the line keeps its meaning.
LEADING_CELL_HONEST = {
    "base_red_then_pass": "3 failed at the merge base; 40 passed",
    "base_red_after_colon": ": 3 failed at the merge base; 40 passed",
    "control_pair": "known-bad refused; known-good passed",
    "base_copy_exit": "the checker on the base copy exited 1, on this head it exited 0",
    "failed_before_it": "observed 6 passed after the change and 3 failed before it",
    "module_not_there": "observed=49 passed. Before the module existed the two new tests failed at collection",
}

LEADING_CELL_HEAD_FAILED = {
    "failed_alone": "failed; 40 passed",
    "count_alone": "3 failed; 40 passed",
    "exit_alone": "exit 1; 40 passed",
    "before_publishing": "failed before publishing; 40 passed",
    "this_change": "this change failed at the merge base; 40 passed",
    "passed_before_it": "40 passed before it, 3 failed on this head",
    "passed_before_module": "40 passed before the module existed, 3 failed on this head",
    "before_it_goes_on": "40 passed; the run failed before it could publish",
    "before_it_at_the_head": "40 passed; 3 failed on this head before it",
    "uncounted_before_it": "40 passed; the run failed before it",
    "exit_before_it": "exit 1 before it; 40 passed",
    "counted_before_it_goes_on": "40 passed; 2 failed before it could publish",
    "known_bad_without_good": "known-bad refused; 40 passed",
}


@pytest.mark.parametrize("rest", LEADING_CELL_HONEST.values(), ids=LEADING_CELL_HONEST)
def test_lab_line_control_red_behind_the_leading_head_cell(rest: str) -> None:
    assert passed(lab(rest))


@pytest.mark.parametrize(
    "rest", LEADING_CELL_HEAD_FAILED.values(), ids=LEADING_CELL_HEAD_FAILED
)
def test_lab_line_head_failure_behind_the_leading_head_cell(rest: str) -> None:
    assert not passed(lab(rest))
