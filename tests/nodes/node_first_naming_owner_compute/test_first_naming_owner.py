# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A merged change belongs to the job whose row named it first (OMN-28682).

The first test is the recorded case as invented rows with the recorded distances, run through the hourly tick. The
others ask the node's handler one row of the rule at a time. The handler is imported inside the helper, so that the
recorded case fails on its own answer before the node exists.
"""

from __future__ import annotations

import typing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.nodes.first_naming_tick_harness import Job, Pr, before, run_tick

pytestmark = pytest.mark.unit

T = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
SECOND = timedelta(seconds=1)


def at(seconds: int) -> datetime:
    return T + seconds * SECOND


def job(
    version: str,
    claimed: datetime,
    *,
    claim: bool = False,
    handed: datetime | None = None,
    end: bool = False,
    ended: datetime | None = None,
) -> dict[str, Any]:
    return {
        "version": version,
        "claim_names_it": claim,
        "claimed_at": claimed,
        "handed_at": handed,
        "end_names_it": end,
        "ended_at": ended,
    }


def owner(*facts: dict[str, Any]) -> str | None:
    """Ask the node. The request's type is read from the handler, so moving the records does not move this check."""
    from omnimarket.nodes.node_first_naming_owner_compute.handlers.handler_first_naming_owner_compute import (
        HandlerFirstNamingOwnerCompute,
    )

    handler = HandlerFirstNamingOwnerCompute()
    request_type = typing.get_type_hints(handler.handle)["request"]
    return handler.handle(request_type.model_validate({"facts": facts})).first_owner


def test_recorded_case_the_later_claim_named_the_change_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = "omnimarket#501"
    first_claim = before(6000)
    jobs = [
        Job(
            lane="second",
            version="2",
            claimed=first_claim,
            ended=before(2630),
            end_pr=change,
        ),
        Job(
            lane="first",
            version="1.1",
            claimed=first_claim + 82 * SECOND,
            handoffs=[(before(2788), change)],
        ),
    ]
    run = run_tick(tmp_path, monkeypatch, jobs, [Pr(501)])
    assert run.code == 0
    assert run.merged() == {"control": "0", "1.1": "1", "2": "0"}


def assert_named_at(subject: dict[str, Any], instant: datetime) -> None:
    """``subject`` (version 2) named the change at ``instant``: another version a second before wins, one second
    after loses, and at the same instant nobody owns it."""
    assert owner(subject, job("1.1", instant - SECOND, claim=True)) == "1.1"
    assert owner(subject, job("1.1", instant, claim=True)) is None
    assert owner(subject, job("1.1", instant + SECOND, claim=True)) == "2"


def test_the_claim_that_names_it_counts_at_the_claim_time() -> None:
    assert_named_at(job("2", at(0), claim=True, ended=at(600)), at(0))


def test_a_hand_off_message_counts_at_its_own_time() -> None:
    assert_named_at(job("2", at(0), handed=at(300), ended=at(600)), at(300))


def test_the_closing_row_counts_at_its_own_time() -> None:
    assert_named_at(job("2", at(0), end=True, ended=at(600)), at(600))


def test_the_earliest_naming_owns_it_whatever_the_order_of_the_claims() -> None:
    early_claim_late_naming = job("2", at(0), handed=at(400))
    late_claim_early_naming = job("1.1", at(82), handed=at(242))
    assert owner(early_claim_late_naming, late_claim_early_naming) == "1.1"
    assert owner(late_claim_early_naming, early_claim_late_naming) == "1.1"


def test_two_versions_at_the_same_instant_give_nobody() -> None:
    one = job("2", at(0), handed=at(300))
    other = job("1.1", at(10), handed=at(300))
    assert owner(one, other) is None
    assert owner(other, one) is None


def test_two_jobs_of_one_version_at_the_same_instant_give_that_version() -> None:
    one = job("2", at(0), handed=at(300))
    other = job("2", at(10), handed=at(300))
    assert owner(one, other) == "2"
