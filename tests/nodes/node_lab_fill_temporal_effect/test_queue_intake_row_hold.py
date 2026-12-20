# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the hold a fill producer declares for a draft or umbrella-titled change before any criterion is read."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    HOLD_REASON_DRAFT,
    HOLD_REASON_UMBRELLA,
    RowHold,
    declare_row_hold,
    park_key,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-18T20:00:00Z"
HOUR_AGO = "2026-12-18T19:00:00Z"
TWO_DAYS_AGO = "2026-12-16T19:00:00Z"
UMBRELLA = frozenset({"OMN-17427", "OMN-19998"})


def _hold(
    pr: str,
    ticket: str,
    title: str,
    *,
    draft: bool,
    parked: dict[str, str] | None = None,
) -> RowHold:
    return declare_row_hold(
        pr, ticket, title, draft, UMBRELLA, parked=parked or {}, now=NOW
    )


def test_fill_row_hold_draft_parks_recorded_cases() -> None:
    for pr, ticket, title in (
        ("omnimarket#8149", "OMN-27875", "OMN-27875: criteria fix"),
        ("sibling#992", "", "a change with no contract"),
    ):
        hold = _hold(pr, ticket, title, draft=True)
        assert hold.hold is True
        assert hold.reason == HOLD_REASON_DRAFT == "draft-held"
        assert (hold.pr, hold.ticket, hold.title) == (pr, ticket, title)
        assert hold.park == park_key(ticket, pr, HOLD_REASON_DRAFT)


def test_fill_row_hold_draft_second_fill_writes_no_second_park_row() -> None:
    first = _hold("omnimarket#8149", "OMN-27875", "t", draft=True)
    assert first.park is not None
    second = _hold(
        "omnimarket#8149", "OMN-27875", "t", draft=True, parked={first.park: HOUR_AGO}
    )
    assert second.hold is True
    assert second.park is None
    third = _hold(
        "omnimarket#8149",
        "OMN-27875",
        "t",
        draft=True,
        parked={first.park: TWO_DAYS_AGO},
    )
    assert third.park == first.park


def test_fill_row_hold_draft_non_draft_returns_no_hold() -> None:
    hold = _hold("omnimarket#9000", "OMN-27875", "OMN-27875: x", draft=False)
    assert hold.hold is False
    assert hold.reason == ""
    assert hold.park is None


def test_fill_row_hold_umbrella_parks_umbrella_title() -> None:
    hold = _hold("omnimarket#8202", "OMN-17427", "OMN-17427: sweep", draft=False)
    assert hold.hold is True
    assert hold.reason == HOLD_REASON_UMBRELLA == "umbrella-title"
    assert hold.ticket == "OMN-17427"
    assert hold.park == park_key("OMN-17427", "omnimarket#8202", HOLD_REASON_UMBRELLA)


def test_fill_row_hold_umbrella_child_title_is_not_parked() -> None:
    hold = _hold("omnimarket#8210", "OMN-27875", "OMN-27875: child", draft=False)
    assert hold.hold is False
    assert hold.park is None


def test_fill_row_hold_umbrella_title_names_umbrella_when_ticket_differs() -> None:
    hold = _hold("omnimarket#8202", "OMN-27875", "OMN-17427: sweep", draft=False)
    assert hold.reason == HOLD_REASON_UMBRELLA


def test_fill_row_hold_order_draft_with_criteria_never_reaches_proves() -> None:
    reached: list[str] = []

    def proves(pr: str) -> str:
        reached.append(pr)
        return "bind-first"

    labelled = "ticket-criteria: OMN-27875\n> AC1: the door refuses an unsited row"
    hold = _hold("omnimarket#8149", "OMN-27875", labelled, draft=True)
    if not hold.hold:
        proves("omnimarket#8149")
    assert hold.reason == HOLD_REASON_DRAFT
    assert reached == []
    umbrella_draft = _hold("omnimarket#8202", "OMN-17427", "OMN-17427: x", draft=True)
    assert umbrella_draft.reason == HOLD_REASON_DRAFT
