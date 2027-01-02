# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three step decisions of OMN-28694 and the positions of admit, answered by hand."""

from __future__ import annotations

from typing import Any

import pytest

from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_rows import (
    claim_fact,
    closing_fact,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_steps import (
    complete,
    orders_of,
    outcome,
    plan,
    prepare,
    resolution,
    row,
    stored,
)

pytestmark = pytest.mark.unit


# --- plan ------------------------------------------------------------------------------------

_PLAN: dict[str, tuple[dict[str, Any], str, str]] = {
    "asks_the_setting_only_for_an_asked_claim": (
        {"setting": "not-read"},
        "read-setting",
        "none",
    ),
    "asks_the_setting_on_a_file_too": (
        {"setting": "not-read", "storage": "file"},
        "read-setting",
        "none",
    ),
    "off": ({"setting": "off"}, "bypass", "rule-off"),
    "absent_is_off": ({"setting": "absent"}, "bypass", "rule-off"),
    "unread_setting_lets_through": ({"setting": "unread"}, "bypass", "setting-unread"),
    "unread_setting_on_a_file": (
        {"setting": "unread", "storage": "file"},
        "bypass",
        "setting-unread",
    ),
    "off_on_a_file": ({"setting": "off", "storage": "file"}, "bypass", "rule-off"),
    "a_file_cannot_judge": (
        {"setting": "refuse", "storage": "file"},
        "bypass",
        "not-judged-here",
    ),
    "a_prior_refusal_wins": (
        {"setting": "not-read", "prior": "refused"},
        "refuse",
        "prior-refusal",
    ),
    "a_prior_refusal_wins_over_an_unread_setting": (
        {"setting": "unread", "prior": "refused"},
        "refuse",
        "prior-refusal",
    ),
    "a_prior_retry_is_kept": ({"prior": "retry"}, "retry", "prior-retry"),
}


@pytest.mark.parametrize("name", list(_PLAN))
def test_one_open_claim_per_lane_steps_plan(name: str) -> None:
    values, action, reason = _PLAN[name]
    got = plan([row(0)], **values)
    assert (got["action"], got["reason"], got["checks"]) == (action, reason, [])


_NOT_ASKED: dict[str, dict[str, Any]] = {
    "a_status_row_of_the_runner": row(0, "STATUS"),
    "a_terminal_row_of_the_runner": row(0, "TERMINAL"),
    "a_message_row": row(0, "MSG"),
    "another_writer": row(0, actor="claude:opus:session"),
    "no_run": row(0, run=""),
    "no_lane": row(0, lane=""),
    "no_host": row(0, host=""),
    "the_cloud": row(0, host="cloud"),
    "a_cloud_account": row(0, host="cloud:account-a"),
    "a_child": row(0, parent="OMN-1"),
}


@pytest.mark.parametrize("name", list(_NOT_ASKED))
def test_one_open_claim_per_lane_steps_not_asked(name: str) -> None:
    got = plan([_NOT_ASKED[name]], setting="not-read")
    assert (got["action"], got["reason"]) == ("bypass", "no-claim-asked")


def test_one_open_claim_per_lane_steps_a_host_that_only_starts_like_cloud() -> None:
    assert plan([row(0, host="cloudy:1")])["action"] == "check"


def test_one_open_claim_per_lane_steps_checks_stand_in_request_order() -> None:
    rows = [
        row(0, lane="a", run="r1"),
        row(1, "STATUS"),
        row(2, lane="b", run="r2"),
        row(3, lane="a", run="r3", parent="OMN-1"),
        row(4, lane="a", run="r4"),
    ]
    got = plan(rows)
    assert (got["action"], got["reason"]) == ("check", "none")
    assert [
        (c["row_id"], c["lane"], c["asked_run"], c["earlier_row_ids"])
        for c in got["checks"]
    ] == [(0, "a", "r1", []), (2, "b", "r2", [0, 1]), (4, "a", "r4", [0, 1, 2, 3])]


# --- prepare ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("read", "state"), [("unavailable", "unavailable"), ("failed", "unread")]
)
def test_one_open_claim_per_lane_steps_a_history_not_read(
    read: str, state: str
) -> None:
    got = prepare([stored(1, 0, row(1))], read=read)
    assert got == {"state": state, "orders": [], "admissions": []}


def test_one_open_claim_per_lane_steps_no_row_is_one_empty_order() -> None:
    first = prepare([])
    assert (first["state"], orders_of(first), first["admissions"]) == (
        "resolve",
        [()],
        [],
    )
    second = prepare([], resolved=[resolution(())])
    assert second["state"] == "ready"
    assert second["admissions"] == [
        {"rows": [], "asked_run": "r9", "history_read": True}
    ]


def _fact(
    position: int,
    kind: str,
    run: str,
    stamp: str,
    closed: int | None = None,
    *,
    runner: bool = True,
    child: bool = False,
) -> dict[str, Any]:
    return {
        "position": position,
        "kind": kind,
        "stamp": stamp,
        "run": run,
        "is_runner": runner,
        "is_child": child,
        "closed_position": closed,
    }


def test_one_open_claim_per_lane_steps_numbered_rows_stand_by_number() -> None:
    late, early = "2026-12-01T12:00:00Z", "2026-12-01T09:00:00Z"
    history = [
        stored(7, 0, row(3, "TERMINAL", run="r1", stamp=early, actor="agent:x")),
        stored(5, 30, row(1, run="r1", stamp=late)),
        stored(6, 1, row(2, run="r2", stamp=early, actor="claude:x", parent="OMN-1")),
    ]
    first = prepare(history)
    assert (first["state"], orders_of(first)) == ("resolve", [(1, 2, 3)])
    got = prepare(history, resolved=[resolution((1, 2, 3), (3, 1))])
    assert got["state"] == "ready"
    assert got["admissions"] == [
        {
            "asked_run": "r9",
            "history_read": True,
            "rows": [
                _fact(1, "claim", "r1", late),
                _fact(2, "claim", "r2", early, runner=False, child=True),
                _fact(3, "closing", "r1", early, 1, runner=False),
            ],
        }
    ]


def test_one_open_claim_per_lane_steps_only_the_lanes_claims_and_closings() -> None:
    history = [
        stored(1, 0, row(1)),
        stored(2, 0, row(2, lane="b")),
        stored(3, 0, row(3, "STATUS")),
        stored(4, 0, row(4, "")),
    ]
    earlier = [row(5, lane="b"), row(6, run="r2"), row(7, "MSG")]
    assert orders_of(prepare(history, earlier)) == [(1, 6)]


def test_one_open_claim_per_lane_steps_unnumbered_first_then_numbered_then_batch() -> (
    None
):
    history = [
        stored(1, 0, row(1)),
        stored(None, 50, row(2)),
        stored(2, 0, row(3)),
        stored(None, 40, row(4)),
    ]
    assert orders_of(prepare(history, [row(5), row(6)])) == [(4, 2, 1, 3, 5, 6)]


def test_one_open_claim_per_lane_steps_equal_times_without_a_number_are_tied() -> None:
    history = [stored(None, 5, row(1)), stored(None, 5, row(2)), stored(1, 5, row(3))]
    assert orders_of(prepare(history)) == [(1, 2, 3), (2, 1, 3)]


def test_one_open_claim_per_lane_steps_three_tied_rows() -> None:
    history = [stored(None, 5, row(n)) for n in (1, 2, 3)]
    assert orders_of(prepare(history)) == [
        (1, 2, 3),
        (1, 3, 2),
        (2, 1, 3),
        (2, 3, 1),
        (3, 1, 2),
        (3, 2, 1),
    ]


def test_one_open_claim_per_lane_steps_two_tied_groups_multiply() -> None:
    history = [
        stored(None, 5, row(1)),
        stored(None, 6, row(3)),
        stored(None, 5, row(2)),
        stored(None, 6, row(4)),
    ]
    assert orders_of(prepare(history)) == [
        (1, 2, 3, 4),
        (1, 2, 4, 3),
        (2, 1, 3, 4),
        (2, 1, 4, 3),
    ]


def test_one_open_claim_per_lane_steps_numbers_decide_equal_stamps_and_times() -> None:
    history = [stored(2, 5, row(2)), stored(1, 5, row(1))]
    assert orders_of(prepare(history)) == [(1, 2)]


def test_one_open_claim_per_lane_steps_each_order_needs_its_own_resolution() -> None:
    history = [
        stored(None, 5, row(1, run="r1")),
        stored(None, 5, row(2, run="r2")),
        stored(1, 9, row(3, "TERMINAL", run="")),
    ]
    one = prepare(history, resolved=[resolution((1, 2, 3), (3, 2))])
    assert (one["state"], orders_of(one), one["admissions"]) == (
        "resolve",
        [(1, 2, 3), (2, 1, 3)],
        [],
    )
    both = prepare(
        history,
        resolved=[
            resolution((2, 1, 3), (3, 1)),
            resolution((1, 2, 3), (3, 2)),
        ],
    )
    assert both["state"] == "ready"
    seen = {
        tuple(order["row_ids"]): [
            (r["run"], r["closed_position"]) for r in facts["rows"]
        ]
        for order, facts in zip(both["orders"], both["admissions"], strict=True)
    }
    assert seen == {
        (1, 2, 3): [("r1", None), ("r2", None), ("", 2)],
        (2, 1, 3): [("r2", None), ("r1", None), ("", 2)],
    }


def test_one_open_claim_per_lane_steps_a_closing_row_without_a_target() -> None:
    history = [stored(1, 0, row(1)), stored(2, 0, row(2, "TERMINAL"))]
    for closes in ([(2, None)], []):
        got = prepare(history, resolved=[resolution((1, 2), *closes)])
        assert [r["closed_position"] for r in got["admissions"][0]["rows"]] == [
            None,
            None,
        ]


# --- complete --------------------------------------------------------------------------------

_ROWS = [row(n, host=f"h{n}", run=f"run{n}") for n in (10, 11, 12)]
_ACCEPT = (("accept", ()),)
_REFUSE = (("refuse", (1,)),)


def _short(got: dict[str, Any]) -> tuple[str, str, str, int, list[int]]:
    return (
        got["action"],
        got["reason"],
        got["lane"],
        got["open_count"],
        [claim["row_id"] for claim in got["claims"]],
    )


_COMPLETE: dict[str, tuple[list[dict[str, Any]], int, tuple[Any, ...]]] = {
    "all_pass": ([outcome()], 1, ("accept", "none", "", 0, [])),
    "more_to_read": ([outcome()], 2, ("read-next", "none", "", 0, [])),
    "nothing_read_yet": ([], 1, ("read-next", "none", "", 0, [])),
    "unread": (
        [outcome("unread", ())],
        1,
        ("refuse", "history-unread", "a", 0, []),
    ),
    "left_unresolved": (
        [outcome("resolve", ())],
        1,
        ("refuse", "history-unread", "a", 0, []),
    ),
    "ready_with_no_answer": (
        [outcome("ready", ())],
        1,
        ("refuse", "history-unread", "a", 0, []),
    ),
    "unavailable": (
        [outcome("unavailable", ())],
        1,
        ("retry", "store-unavailable", "a", 0, []),
    ),
    "open": ([outcome(answers=_REFUSE)], 1, ("refuse", "open-claim", "a", 1, [10])),
    "two_open": (
        [outcome(answers=(("refuse", (1, 3)),))],
        1,
        ("refuse", "open-claim", "a", 2, [10, 12]),
    ),
    "the_orders_disagree": (
        [outcome(answers=(("accept", ()), ("refuse", (1,))))],
        1,
        ("refuse", "history-unread", "a", 0, []),
    ),
    "every_order_refuses_another_claim": (
        [
            outcome(
                answers=(("refuse", (1,)), ("refuse", (1,))),
                orders=[(10, 11, 12), (11, 10, 12)],
            )
        ],
        1,
        ("refuse", "open-claim", "a", 1, []),
    ),
    "only_the_claim_open_in_every_order_is_named": (
        [
            outcome(
                answers=(("refuse", (1, 3)), ("refuse", (3,))),
                orders=[(10, 11, 12), (11, 10, 12)],
            )
        ],
        1,
        ("refuse", "open-claim", "a", 1, [12]),
    ),
    "a_claim_keeps_its_identity_across_orders": (
        [
            outcome(
                answers=(("refuse", (1,)), ("refuse", (2,))),
                orders=[(10, 11, 12), (11, 10, 12)],
            )
        ],
        1,
        ("refuse", "open-claim", "a", 1, [10]),
    ),
    "the_first_refusal_is_kept_over_a_later_failure": (
        [
            outcome(),
            outcome(answers=_REFUSE, lane="b"),
            outcome("unavailable", (), lane="c"),
        ],
        3,
        ("refuse", "open-claim", "b", 1, [10]),
    ),
    "the_first_unread_is_kept_over_a_later_open_claim": (
        [outcome("unread", ()), outcome(answers=_REFUSE, lane="b")],
        2,
        ("refuse", "history-unread", "a", 0, []),
    ),
    "a_refusal_needs_no_further_read": (
        [outcome(answers=_REFUSE)],
        3,
        ("refuse", "open-claim", "a", 1, [10]),
    ),
}


@pytest.mark.parametrize("name", list(_COMPLETE))
def test_one_open_claim_per_lane_steps_complete(name: str) -> None:
    outcomes, planned, expected = _COMPLETE[name]
    assert _short(complete(outcomes, planned, _ROWS)) == expected


def test_one_open_claim_per_lane_steps_a_named_claim_carries_its_row() -> None:
    got = complete([outcome(answers=(("refuse", (2,)),))], 1, _ROWS)
    assert got["claims"] == [_ROWS[1]]


# --- admit: positions beside runs ------------------------------------------------------------


def _admit(facts: list[dict[str, Any]], read: bool = True) -> tuple[Any, ...]:
    from omnimarket.models.model_lane_open_claim import (
        ModelLaneAdmissionFacts,
        ModelLaneOpenClaimComputeRequest,
        ModelLaneRow,
    )
    from omnimarket.nodes.node_lane_open_claim_compute.handlers.handler_lane_open_claim_compute import (
        HandlerLaneOpenClaimCompute,
    )

    answer = (
        HandlerLaneOpenClaimCompute()
        .handle(
            ModelLaneOpenClaimComputeRequest(
                facts=ModelLaneAdmissionFacts(
                    rows=tuple(ModelLaneRow(**f) for f in facts),
                    asked_run="r9",
                    history_read=read,
                )
            )
        )
        .admit
    )
    return answer.outstanding_runs, answer.outstanding_positions


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        ([claim_fact(1, "r1"), claim_fact(2, "r2")], (("r1", "r2"), (1, 2))),
        (
            [claim_fact(1, "r1"), claim_fact(2, "r1"), closing_fact(3, 2, "r1")],
            (("r1",), (1,)),
        ),
        (
            [claim_fact(1, "r1"), claim_fact(2, "r1", child=True)],
            (("r1",), (1,)),
        ),
        ([claim_fact(5, "r2"), claim_fact(3, "r1")], (("r1", "r2"), (3, 5))),
        ([], ((), ())),
    ],
    ids=["two", "closed_newer_same_run", "child_same_run", "by_position", "none"],
)
def test_one_open_claim_per_lane_steps_admit_positions(
    facts: list[dict[str, Any]], expected: tuple[Any, ...]
) -> None:
    assert _admit(facts) == expected


def test_one_open_claim_per_lane_steps_admit_unread_has_no_position() -> None:
    assert _admit([claim_fact(1, "r1")], read=False) == ((), ())
