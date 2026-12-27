# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A requirement the closer cannot read, or one number with two texts, leaves the ticket open and is named (OMN-28356).

Every case is a whole ``run_ticket`` over a fake tracker: beside a readable ``AC1`` bound by a passing check, the
ticket holds another requirement that the closer must not lose.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_sprint_closer_effect.models import ModelTicketOutcome
from tests.nodes.node_sprint_closer_effect.closer_seam import (
    Linear,
    one_criterion,
    passing,
    run_closer,
)

UNREAD = (
    "{} is open: the closer cannot read its words; it reads only a checkbox line "
    "with AC and a plain number"
)
TWICE = "{} is open: the ticket states it twice with different words"

OTHER_FORMS = [
    pytest.param("AC1b", "- [ ] AC1b: two", id="letter_suffix"),
    pytest.param("DOD1", "- [ ] DOD1: two", id="dod"),
    pytest.param("AC2", "- AC2: two", id="bullet"),
    pytest.param("AC2", "1. AC2: two", id="numbered"),
    pytest.param("AC2", "AC2: two", id="bare"),
    pytest.param("AC2", "**AC2**: two", id="bold"),
]


def _run(
    description: str, tmp_path: Path, state: dict[str, Any] | None = None
) -> tuple[ModelTicketOutcome, Linear]:
    tracker = Linear(description)
    return run_closer(tracker, state or passing(), tmp_path), tracker


def _two_checks(label: str) -> dict[str, Any]:
    """``passing()`` plus a second passing check that runs other tests and binds ``label``."""
    state = passing()
    state["checks"].append(
        {
            **state["checks"][0],
            "evidence_id": "c2",
            "binds_ac": [label],
            "test_commands": ["uv run pytest tests/test_two.py -q"],
        }
    )
    return state


def _left(outcome: ModelTicketOutcome, tracker: Linear, reason: str) -> None:
    assert outcome.verdict == "leave"
    assert reason in outcome.missing
    assert tracker.state != "Done"


@pytest.mark.parametrize("bound", [False, True], ids=["unbound", "bound"])
@pytest.mark.parametrize(("label", "line"), OTHER_FORMS)
def test_every_number_the_closer_cannot_read_is_named(
    tmp_path: Path, label: str, line: str, bound: bool
) -> None:
    state = _two_checks(label) if bound else passing()
    outcome, tracker = _run(f"{one_criterion()}\n{line}\n", tmp_path, state)
    _left(outcome, tracker, UNREAD.format(label))
    assert UNREAD.format("AC1") not in outcome.missing


def test_every_number_of_a_ticket_of_bullets_is_named(tmp_path: Path) -> None:
    outcome, tracker = _run(
        "## Acceptance criteria\n\n- AC1: one\n- AC2: two\n", tmp_path
    )
    _left(outcome, tracker, UNREAD.format("AC1"))
    assert UNREAD.format("AC2") in outcome.missing
    assert not any("labels no acceptance criterion" in m for m in outcome.missing)


def test_every_number_of_a_plain_checkbox_ticket_still_closes(tmp_path: Path) -> None:
    outcome, tracker = _run(one_criterion(), tmp_path)
    assert outcome.verdict == "close", outcome.missing
    assert tracker.state == "Done"


@pytest.mark.parametrize(
    "second",
    [
        pytest.param(
            "- [ ] AC1: other -- falsifier: uv run pytest tests/test_one.py -q",
            id="checkbox",
        ),
        pytest.param("AC1: other", id="bare"),
    ],
)
@pytest.mark.parametrize("reported", [True, False], ids=["checked", "no_check"])
def test_a_number_stated_twice_is_left_with_that_reason(
    tmp_path: Path, second: str, reported: bool
) -> None:
    state = passing()
    if not reported:
        state["checks"] = []
    outcome, tracker = _run(f"{one_criterion()}\n{second}\n", tmp_path, state)
    _left(outcome, tracker, TWICE.format("AC1"))
    assert outcome.missing.count(TWICE.format("AC1")) == 1


def test_a_number_stated_twice_with_other_spacing_holds_nothing(
    tmp_path: Path,
) -> None:
    again = "- [ ]  AC1:   one  --  falsifier:  uv run pytest tests/test_one.py -q"
    outcome, _ = _run(f"{one_criterion()}{again}\n", tmp_path)
    assert outcome.verdict == "close", outcome.missing
