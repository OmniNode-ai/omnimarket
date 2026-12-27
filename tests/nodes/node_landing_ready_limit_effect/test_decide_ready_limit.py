# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ready limit's pure decision, one negative control per rule (OMN-27100)."""

from __future__ import annotations

import pytest

from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.nodes.node_landing_ready_limit_effect.handlers.decide_ready_limit import (
    class_index,
    decide_ready_limit,
)
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyChange,
    ModelTicketParents,
)
from tests.nodes.node_landing_ready_limit_effect.support import (
    FIRST,
    LABEL,
    REPO,
    REST,
    SECOND,
    TICKETS,
    change,
    settings,
    waiting,
)

pytestmark = pytest.mark.unit


def _moves(
    changes: list[ModelReadyChange], config: ModelLandingPriority | None = None
) -> dict[int, str]:
    plan = decide_ready_limit(REPO, changes, TICKETS, config or settings())
    return {row.number: row.move for row in plan.rows}


def test_landing_priority_order_is_class_then_oldest() -> None:
    changes = [change(1, REST), change(2, SECOND), change(4, FIRST), change(3, FIRST)]
    plan = decide_ready_limit(REPO, changes, TICKETS, settings())
    assert [row.number for row in plan.rows] == [3, 4, 2, 1]
    assert [row.move for row in plan.rows] == ["keep", "keep", "draft", "draft"]


def test_landing_priority_from_setting_changes_the_order() -> None:
    """The same changes, the two classes swapped in the record alone."""
    changes = [change(1, FIRST), change(2, SECOND)]
    classes = settings().model_dump(mode="json")["classes"]
    swapped = settings(1, classes=[classes[1], classes[0], classes[2]])
    assert _moves(changes, settings(1)) == {1: "keep", 2: "draft"}
    assert _moves(changes, swapped) == {1: "draft", 2: "keep"}


def test_landing_ready_limit_drafts_nothing_at_the_limit() -> None:
    assert _moves([change(1), change(2)]) == {1: "keep", 2: "keep"}
    assert _moves([change(1), change(2), change(3)]) == {
        1: "keep",
        2: "keep",
        3: "draft",
    }


def test_landing_ready_limit_drafts_a_few_per_pass() -> None:
    config = settings(
        repositories={REPO: {"ready": 1, "drafts_per_pass": 2, "returns_per_pass": 1}}
    )
    moves = _moves([change(n) for n in range(1, 6)], config)
    assert moves == {1: "keep", 2: "keep", 3: "keep", 4: "draft", 5: "draft"}


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"holds": ("hold-1",)}, "held by hold-1"),
        ({"queued": True}, "in a merge queue"),
    ],
)
def test_a_held_or_queued_change_is_left_and_takes_its_place(
    fields: dict[str, object], why: str
) -> None:
    changes = [change(1), change(2), change(9, **fields)]
    plan = decide_ready_limit(REPO, changes, TICKETS, settings())
    rows = {row.number: row for row in plan.rows}
    assert (rows[9].move, rows[9].why) == ("leave", why)
    assert (rows[1].move, rows[2].move) == ("keep", "draft")
    assert _moves([change(1), change(2), change(9)])[9] == "draft"


def test_an_unread_ticket_leaves_the_change() -> None:
    changes = [change(1), change(2), change(9, "OMN-99")]
    plan = decide_ready_limit(REPO, changes, TICKETS, settings())
    row = next(row for row in plan.rows if row.number == 9)
    assert (row.move, row.why, row.priority_class) == ("leave", "ticket not read", None)


def test_a_collaborators_change_is_not_listed_and_takes_no_place() -> None:
    changes = [change(1), change(2), change(9, author="collaborator")]
    assert _moves(changes) == {1: "keep", 2: "keep"}
    assert _moves([waiting(9, author="collaborator")]) == {}


def test_a_draft_someone_else_made_is_not_touched() -> None:
    """Without the label the draft is a person's own, however high its class and however much room there is."""
    assert _moves([change(1, FIRST, draft=True)]) == {}
    assert _moves([waiting(1, FIRST)]) == {1: "return"}


@pytest.mark.parametrize(
    ("checks", "move"),
    [
        ({"red_checks": 0, "pending_checks": 2}, "keep"),
        ({"red_checks": 0, "pending_checks": 3}, "draft"),
        ({"red_checks": 1, "pending_checks": 0}, "draft"),
        ({"red_checks": 0, "pending_checks": 0, "total_checks": 0}, "draft"),
        ({"red_checks": 0, "pending_checks": 0, "checks_read": False}, "draft"),
    ],
)
def test_only_a_run_near_its_end_keeps_a_change_over_the_limit(
    checks: dict[str, object], move: str
) -> None:
    changes = [change(1, FIRST), change(2, FIRST), change(9, **checks)]
    assert _moves(changes)[9] == move


def test_waiting_changes_come_back_highest_first_a_few_per_pass() -> None:
    changes = [waiting(1, REST), waiting(2, REST), waiting(8, FIRST)]
    assert _moves(changes, settings(5)) == {8: "return", 1: "return", 2: "wait"}


def test_a_conflicted_waiting_change_does_not_block_the_next() -> None:
    changes = [waiting(1, FIRST, conflicted=True), waiting(2, REST)]
    assert _moves(changes) == {1: "leave", 2: "return"}


def test_a_waiting_change_displaces_only_a_lower_class() -> None:
    full = [change(5, SECOND), change(6, REST)]
    assert _moves([*full, waiting(9, FIRST)]) == {9: "return", 5: "keep", 6: "draft"}
    # Older, but of the same class: the ready one keeps its place and its run.
    assert _moves([*full, waiting(1, REST)]) == {5: "keep", 6: "keep", 1: "wait"}


def test_a_second_pass_moves_nothing() -> None:
    """The first pass's answer is stable, so no change flips back and forth."""
    changes = [change(1, REST), change(2, SECOND), change(3, FIRST), change(4, REST)]
    first = _moves(changes)
    after = [
        c.model_copy(update={"draft": True, "labels": (LABEL,)})
        if first[c.number] == "draft"
        else c
        for c in changes
    ]
    assert set(_moves(after).values()) == {"keep", "wait"}


def test_a_ready_change_sheds_a_stale_label() -> None:
    assert _moves([change(1, labels=(LABEL,))]) == {1: "unlabel"}


def test_the_nearest_named_ticket_gives_the_class() -> None:
    tickets = ModelTicketParents(parents={"OMN-30": "OMN-2", "OMN-31": "OMN-30"})
    config = settings()
    assert class_index("OMN-31", tickets, config) == 1
    assert class_index("", tickets, config) == 2
    assert class_index("OMN-31", tickets, settings(ticket_max_depth=1)) is None
    loop = ModelTicketParents(parents={"OMN-40": "OMN-41", "OMN-41": "OMN-40"})
    assert class_index("OMN-40", loop, config) == 2
