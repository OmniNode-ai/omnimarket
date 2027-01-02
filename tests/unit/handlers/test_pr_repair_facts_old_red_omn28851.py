# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28851 AC1: a failed check older than a pending run of the same head is no failing check.

The two shapes are the recorded ones of 2026-12-31 08:36Z: the checks' names and the reds' end
times are real, and no other data of the records is taken in. The pending runs' start times were
not stored yet, so every start time here is made up, and the workflow run ids too: the run
number decides nothing. The rule is reached through the open-change backfill's own ``handle``,
built from the fill's container, the way the running fill builds it.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_open_change_backfill import (
    HandlerOpenChangeBackfill,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_open_change_backfill import (
    ModelOpenChangePlanRequest,
)
from tests.helpers.red_answer_container import (
    build_container,
)

pytestmark = pytest.mark.unit

OLD_RED_END = "2026-12-31T05:38:54Z"  # recorded: CI Summary, failure
SIBLING_RED_END = (
    "2026-12-31T08:22:45Z"  # recorded: repo-evidence / dod-verify, failure
)
# Made up: the pending runs' starts were not stored.
LATER_PENDING_START = "2026-12-31T08:32:00Z"
SIBLING_PENDING_START = "2026-12-31T08:21:30Z"


def _record(
    red_facts: list[list[Any]],
    pending_facts: list[list[Any]] | None = None,
    pending_started_at: list[Any] | None = None,
) -> dict[str, Any]:
    ci: dict[str, Any] = {"red_facts": red_facts}
    if pending_facts is not None:
        ci["pending_facts"] = pending_facts
    if pending_started_at is not None:
        ci["pending_started_at"] = pending_started_at
    return {"cls": "red", "facts": {}, "ci": ci, "review": {}}


def _unanswered(record: dict[str, Any]) -> tuple[str, ...]:
    """The failed checks of the line the backfill plans for this record, none when it plans none."""
    record["facts"] = {
        "state": "OPEN",
        "draft": False,
        "author": "op-login",
        "author_is_bot": False,
        "repo": "omnimarket",
        "number": 91,
        "base": "dev",
        "head_ref": "omn-9001-a-change",
        "head_sha": "a" * 40,
        "title": "fix(OMN-9001): a change",
    }
    plan = HandlerOpenChangeBackfill(build_container()).handle(
        ModelOpenChangePlanRequest(
            changes={"omnimarket#91": record},
            operator_login="op-login",
            operator_assignee="op-id",
            issues=({"id": "OMN-9001", "statusType": "started"},),
            order_terms=(("repair",),),
        )
    )
    return plan.candidates[0].failing if plan.candidates else ()


def test_old_red_with_a_later_run_is_not_failing() -> None:
    record = _record(
        [["CI Summary", "failure", "9100", OLD_RED_END]],
        pending_facts=[["lint", "9101"]],
        pending_started_at=[LATER_PENDING_START],
    )
    assert _unanswered(record) == ()


def test_old_red_with_a_later_run_of_the_same_push_stays_failing() -> None:
    """Shape (b): the pending run started before the red ended; its higher run number decides nothing."""
    record = _record(
        [["repo-evidence / dod-verify", "failure", "9100", SIBLING_RED_END]],
        pending_facts=[["repo-evidence / dod-verify", "9101"]],
        pending_started_at=[SIBLING_PENDING_START],
    )
    assert _unanswered(record) == ("repo-evidence / dod-verify",)


def test_old_red_with_a_later_run_absent_field_leaves_every_red_failing() -> None:
    """While the watcher record holds no ``pending_started_at``, every red counts as today."""
    record = _record(
        [["CI Summary", "failure", "9100", OLD_RED_END]],
        pending_facts=[["lint", "9101"]],
    )
    assert _unanswered(record) == ("CI Summary",)


def test_old_red_with_a_later_run_missing_start_leaves_it_failing() -> None:
    record = _record(
        [["CI Summary", "failure", "9100", OLD_RED_END]],
        pending_facts=[["lint", "9101"]],
        pending_started_at=[""],
    )
    assert _unanswered(record) == ("CI Summary",)


def test_old_red_with_a_later_run_missing_red_end_leaves_it_failing() -> None:
    record = _record(
        [["CI Summary", "failure", "9100"]],
        pending_facts=[["lint", "9101"]],
        pending_started_at=[LATER_PENDING_START],
    )
    assert _unanswered(record) == ("CI Summary",)


def test_old_red_with_a_later_run_empty_red_end_leaves_it_failing() -> None:
    record = _record(
        [["CI Summary", "failure", "9100", ""]],
        pending_facts=[["lint", "9101"]],
        pending_started_at=[LATER_PENDING_START],
    )
    assert _unanswered(record) == ("CI Summary",)


def test_old_red_with_a_later_run_equal_times_stay_failing() -> None:
    record = _record(
        [["CI Summary", "failure", "9100", OLD_RED_END]],
        pending_facts=[["lint", "9101"]],
        pending_started_at=["2026-12-31T05:38:54Z"],
    )
    assert _unanswered(record) == ("CI Summary",)


def test_old_red_with_a_later_run_any_pending_start_answers_not_just_the_first() -> (
    None
):
    record = _record(
        [["CI Summary", "failure", "9100", OLD_RED_END]],
        pending_facts=[["lint", "9101"], ["type", "9102"]],
        pending_started_at=["2026-12-31T05:00:00Z", LATER_PENDING_START],
    )
    assert _unanswered(record) == ()


def test_old_red_with_a_later_run_compares_moments_never_text() -> None:
    """06:32+01:00 is 05:32Z, earlier than the red's 05:38:54Z; a text comparison would drop the red."""
    record = _record(
        [["CI Summary", "failure", "9100", OLD_RED_END]],
        pending_facts=[["lint", "9101"]],
        pending_started_at=["2026-12-31T06:32:00+01:00"],
    )
    assert _unanswered(record) == ("CI Summary",)


def test_old_red_with_a_later_run_a_zone_earlier_in_text_can_be_later() -> None:
    """00:40-05:00 is 05:40Z, later than the red's 05:38:54Z; a text comparison would keep the red."""
    record = _record(
        [["CI Summary", "failure", "9100", OLD_RED_END]],
        pending_facts=[["lint", "9101"]],
        pending_started_at=["2026-12-31T00:40:00-05:00"],
    )
    assert _unanswered(record) == ()


def test_old_red_with_a_later_run_time_without_a_zone_is_unreadable() -> None:
    record = _record(
        [["CI Summary", "failure", "9100", OLD_RED_END]],
        pending_facts=[["lint", "9101"]],
        pending_started_at=["2026-12-31T09:00:00"],
    )
    assert _unanswered(record) == ("CI Summary",)


def test_old_red_with_a_later_run_red_end_without_a_zone_is_unreadable() -> None:
    record = _record(
        [["CI Summary", "failure", "9100", "2026-12-31T05:38:54"]],
        pending_facts=[["lint", "9101"]],
        pending_started_at=[LATER_PENDING_START],
    )
    assert _unanswered(record) == ("CI Summary",)


def test_old_red_with_a_later_run_red_of_the_newest_run_stays_failing() -> None:
    """The red ran last: the pending run started earlier, so nothing answers it."""
    record = _record(
        [["CI Summary", "failure", "9102", SIBLING_RED_END]],
        pending_facts=[["lint", "9101"]],
        pending_started_at=[OLD_RED_END],
    )
    assert _unanswered(record) == ("CI Summary",)


def test_old_red_with_a_later_run_starts_that_are_no_list_stay_failing() -> None:
    record = _record([["CI Summary", "failure", "9100", OLD_RED_END]])
    record["ci"]["pending_started_at"] = 5
    assert _unanswered(record) == ("CI Summary",)
