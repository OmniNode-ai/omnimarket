# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A criterion is met only by evidence of the kind its falsifier asks for (OMN-28224).

The two recorded tickets are ones the closer set Done while a criterion was not done: a check bound to the criterion
passed, and nothing compared that check with the criterion's falsifier.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_eligibility import (
    decide_eligibility,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    IGNORED_SETTINGS,
    judge_wrapping,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCloserAction,
    EnumCloserVerdict,
    ModelTicketEvidence,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import (
    Linear,
    one_criterion,
    passing,
    recorded,
    run_closer,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("ticket_id", "open_criteria"),
    [("OMN-22880", ("AC1",)), ("OMN-27442", ("AC1", "AC2"))],
)
def test_recorded_wrong_close_is_left(
    tmp_path: Path, ticket_id: str, open_criteria: tuple[str, ...]
) -> None:
    ticket = recorded(ticket_id)
    tracker = Linear("\n".join(ticket["criterion_lines"]))
    outcome = run_closer(tracker, ticket, tmp_path, ticket_id)
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert outcome.action is EnumCloserAction.COMMENT_MISSING
    assert "transition" not in tracker.writes
    for label in open_criteria:
        assert any(m.startswith(f"{label} is open:") for m in outcome.missing), label
    # AC3 of OMN-27442 names one test file that a behaviour check ran: it is met.
    assert not any(m.startswith("AC3") for m in outcome.missing)


@pytest.mark.parametrize(
    ("falsifier", "command"),
    [
        ("uv run pytest tests/test_one.py -q", "uv run pytest tests/test_one.py -q"),
        (
            "`uv run pytest tests/test_one.py -q -k name`, failing at the merge base",
            "uv run --frozen pytest tests/test_one.py tests/test_two.py -q --no-cov",
        ),
        (
            "uv run pytest tests/unit/test_one.py -q fails when the guard is removed",
            "cd . && uv run pytest tests/unit -q",
        ),
        (
            "uv run pytest tests/test_one.py -q in omnimarket",
            "uv run pytest tests/test_one.py -q",
        ),
        ("uv run pytest tests/test_one.py -q fails", "uv run pytest tests/test_one.py"),
    ],
)
def test_a_passing_test_run_the_falsifier_names_closes(
    tmp_path: Path, falsifier: str, command: str
) -> None:
    tracker = Linear(one_criterion(falsifier))
    outcome = run_closer(tracker, passing(command), tmp_path)
    assert outcome.action is EnumCloserAction.SET_DONE, outcome.missing
    assert outcome.state_set == "Done"


@pytest.mark.parametrize(
    ("falsifier", "command"),
    [
        # not a test run, or a test run plus something a test run does not show
        ("a test", "uv run pytest tests/test_one.py -q"),
        ("the receipt read back from the lab host", "uv run pytest tests/test_one.py"),
        (
            "uv run pytest of the fixed test plus the floor row's count",
            "uv run pytest tests/test_one.py",
        ),
        (
            "uv run pytest tests/test_one.py and the dev runtime log",
            "uv run pytest tests/test_one.py",
        ),
        (
            "uv run pytest tests/test_one.py fails when the dev log shows the refusal",
            "uv run pytest tests/test_one.py",
        ),
        ("uv run pytest -q", "uv run pytest tests/test_one.py"),
        (
            "uv run pytest tests/test_one.py fails to show the row",
            "uv run pytest tests/test_one.py",
        ),
        ("uv run pytest tests -k name", "uv run pytest tests/test_one.py -k name"),
        # a test run the check did not make
        ("uv run pytest tests/test_other.py", "uv run pytest tests/test_one.py"),
        ("uv run pytest tests/test_one.py", "uv run pytest tests/test_one.py -k one"),
        ("uv run pytest tests/test_one.py", "uv run pytest tests/test_one.py::test_a"),
        ("uv run pytest tests/test_one.py", "uv run pytest tests/test_one.py || true"),
        ("uv run pytest tests/test_one.py", "uv run pytest tests/test_one.py; true"),
        ("uv run pytest tests/test_one.py", "uv run pytest tests/test_one.py | tail"),
        ("uv run pytest tests/test_one.py", "echo uv run pytest tests/test_one.py"),
        (
            "uv run pytest tests/test_one.py",
            "uv run pytest tests/test_one.py --collect-only",
        ),
        (
            "uv run pytest tests/test_one.py in omnibase_infra",
            "uv run pytest tests/test_one.py",
        ),
    ],
)
def test_a_check_that_does_not_answer_the_falsifier_leaves_it_open(
    tmp_path: Path, falsifier: str, command: str
) -> None:
    tracker = Linear(one_criterion(falsifier))
    outcome = run_closer(tracker, passing(command), tmp_path)
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert any(m.startswith("AC1 is open:") for m in outcome.missing)
    assert "transition" not in tracker.writes


def test_a_check_that_proves_no_behaviour_does_not_answer(tmp_path: Path) -> None:
    state = passing()
    state["checks"][0]["proof_class"] = "surrogate"
    outcome = run_closer(Linear(one_criterion()), state, tmp_path)
    assert outcome.verdict is EnumCloserVerdict.LEAVE


def test_a_criterion_with_no_falsifier_is_open(tmp_path: Path) -> None:
    tracker = Linear("## Acceptance criteria\n\n- [x] AC1: one\n")
    outcome = run_closer(tracker, passing(), tmp_path)
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert any("declares no falsifier" in m for m in outcome.missing)


@pytest.mark.parametrize(
    "evidence",
    [
        {"seen_running": ("integration row r1",), "criteria_ticked": ("AC1",)},
        {"merged_prs": ("OmniNode-ai/omnimarket#10",), "child_count": 0},
    ],
)
def test_a_reading_or_a_merged_pull_request_alone_never_closes(
    evidence: dict[str, object],
) -> None:
    ev = ModelTicketEvidence.model_validate(
        {"ticket_id": "OMN-1", "criteria": ("AC1",), **evidence}
    )
    assert decide_eligibility(ev).verdict is EnumCloserVerdict.LEAVE


def test_a_proposed_binding_nobody_accepted_does_not_meet_a_criterion(
    tmp_path: Path,
) -> None:
    state = passing()
    state["checks"][0]["draft_binds_ac"] = ["AC1"]
    tracker = Linear(one_criterion())
    outcome = run_closer(tracker, state, tmp_path)
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert "transition" not in tracker.writes
    assert any("AC1" in m for m in outcome.missing)


@pytest.mark.parametrize(
    ("falsifier", "command"),
    [
        (
            "env MODE=strict uv run pytest tests/test_one.py -q",
            "MODE=strict uv run pytest tests/test_one.py -q",
        ),
        (
            "uv run pytest tests/test_one.py -q",
            "env PYTHONDONTWRITEBYTECODE=1 timeout 600 uv run pytest tests/test_one.py",
        ),
    ],
)
def test_settings_that_agree_close(
    tmp_path: Path, falsifier: str, command: str
) -> None:
    tracker = Linear(one_criterion(falsifier))
    outcome = run_closer(tracker, passing(command), tmp_path)
    assert outcome.action is EnumCloserAction.SET_DONE, outcome.missing


@pytest.mark.parametrize(
    ("falsifier", "command"),
    [
        (
            "uv run pytest tests/test_one.py -q",
            "MODE=loose uv run pytest tests/test_one.py -q",
        ),
        (
            "MODE=strict uv run pytest tests/test_one.py -q",
            "MODE=loose uv run pytest tests/test_one.py -q",
        ),
        (
            "MODE=strict uv run pytest tests/test_one.py -q",
            "uv run pytest tests/test_one.py -q",
        ),
        (
            "uv run pytest tests/test_one.py -q",
            "export MODE=loose && uv run pytest tests/test_one.py -q",
        ),
        (
            "MODE='a b' uv run pytest tests/test_one.py -q",
            "uv run pytest tests/test_one.py -q",
        ),
    ],
)
def test_settings_that_differ_or_cannot_be_read_leave_it_open(
    tmp_path: Path, falsifier: str, command: str
) -> None:
    tracker = Linear(one_criterion(falsifier))
    outcome = run_closer(tracker, passing(command), tmp_path)
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert any(m.startswith("AC1 is open:") for m in outcome.missing)
    assert "transition" not in tracker.writes


def test_an_and_inside_a_quote_does_not_split_the_command() -> None:
    asked = "uv run pytest tests/test_one.py -q"
    ran = 'uv run pytest tests/test_one.py -q -k "a \\" && b"'
    assert judge_wrapping(asked, ran, IGNORED_SETTINGS) == ("same",)
