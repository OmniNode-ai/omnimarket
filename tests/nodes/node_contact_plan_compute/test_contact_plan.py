# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC2 of OMN-28994: a filled CRM field is never in a fill row; one changed row changes the fingerprint. Made-up data."""

from __future__ import annotations

import pytest

from omnimarket.models.meeting_contacts.model_meeting_contact_candidate import (
    ModelMeetingContactCandidate,
)
from omnimarket.nodes.node_contact_plan_compute.handlers.handler_contact_plan_compute import (
    HandlerContactPlanCompute,
)
from omnimarket.nodes.node_contact_plan_compute.models.model_contact_plan_request import (
    ModelContactPlanRequest,
    ModelCrmContact,
)


def _c(email: str, name: str = "") -> ModelMeetingContactCandidate:
    return ModelMeetingContactCandidate(email=email, display_name=name)


def _run(candidates, existing=(), complete: bool = True):
    return HandlerContactPlanCompute().handle(
        ModelContactPlanRequest(
            candidates=tuple(candidates),
            existing=tuple(existing),
            lookup_complete=complete,
        )
    )


def _rows(result):
    return {r.email: r for r in result.rows}


@pytest.mark.unit
def test_new_address_is_created_with_split_name() -> None:
    row = _rows(_run([_c("a@outside.example.net", "Ada  van Made")]))[
        "a@outside.example.net"
    ]
    assert (row.action, row.firstname, row.lastname, row.contact_id) == (
        "create",
        "Ada",
        "van Made",
        "",
    )


@pytest.mark.unit
def test_single_word_name_fills_first_name_only() -> None:
    row = _rows(_run([_c("a@outside.example.net", "Ada")]))["a@outside.example.net"]
    assert (row.firstname, row.lastname) == ("Ada", "")


@pytest.mark.unit
def test_filled_field_is_never_in_a_fill_row() -> None:
    existing = [
        ModelCrmContact(contact_id="1", email="A@outside.example.net", firstname="Kept")
    ]
    row = _rows(_run([_c("a@outside.example.net", "New Last")], existing))[
        "a@outside.example.net"
    ]
    assert (row.action, row.contact_id, row.firstname, row.lastname) == (
        "fill",
        "1",
        "",
        "Last",
    )


@pytest.mark.unit
def test_whitespace_only_field_counts_as_empty() -> None:
    existing = [
        ModelCrmContact(contact_id="1", email="a@outside.example.net", firstname="  ")
    ]
    row = _rows(_run([_c("a@outside.example.net", "Ada")], existing))[
        "a@outside.example.net"
    ]
    assert (row.action, row.firstname) == ("fill", "Ada")


@pytest.mark.unit
def test_nothing_to_add_is_unchanged() -> None:
    existing = [
        ModelCrmContact(
            contact_id="1", email="a@outside.example.net", firstname="K", lastname="L"
        )
    ]
    row = _rows(_run([_c("a@outside.example.net", "Other Name")], existing))[
        "a@outside.example.net"
    ]
    assert (row.action, row.firstname, row.lastname) == ("unchanged", "", "")


@pytest.mark.unit
def test_two_records_for_one_address_count_as_filled_if_either_is() -> None:
    existing = [
        ModelCrmContact(contact_id="2", email="a@outside.example.net", lastname="L"),
        ModelCrmContact(contact_id="1", email="a@outside.example.net", firstname="K"),
    ]
    first = _run([_c("a@outside.example.net", "Other Name")], existing)
    again = _run([_c("a@outside.example.net", "Other Name")], list(reversed(existing)))
    assert first.rows[0].action == "unchanged"
    assert first.rows[0].contact_id == "1"
    assert first.list_sha256 == again.list_sha256


@pytest.mark.unit
def test_order_does_not_change_rows_or_fingerprint() -> None:
    a, b = _c("a@outside.example.net", "A One"), _c("b@outside.example.net", "B Two")
    first, second = _run([a, b]), _run([b, a])
    assert [r.email for r in first.rows] == [
        "a@outside.example.net",
        "b@outside.example.net",
    ]
    assert first.list_sha256 == second.list_sha256
    assert len(first.list_sha256) == 64


@pytest.mark.unit
@pytest.mark.parametrize(
    ("candidates", "existing"),
    [
        (
            [
                _c("a@outside.example.net", "A Changed"),
                _c("b@outside.example.net", "B Two"),
            ],
            [],
        ),
        ([_c("a@outside.example.net", "A One")], []),
        (
            [
                _c("a@outside.example.net", "A One"),
                _c("b@outside.example.net", "B Two"),
            ],
            [ModelCrmContact(contact_id="9", email="b@outside.example.net")],
        ),
        (
            [
                _c("a@outside.example.net", "A One"),
                _c("c@outside.example.net", "B Two"),
            ],
            [],
        ),
    ],
)
def test_one_changed_row_changes_the_fingerprint(candidates, existing) -> None:
    base = _run(
        [_c("a@outside.example.net", "A One"), _c("b@outside.example.net", "B Two")]
    )
    assert _run(candidates, existing).list_sha256 != base.list_sha256


@pytest.mark.unit
def test_unread_lookup_plans_nothing_and_has_no_fingerprint() -> None:
    result = _run([_c("a@outside.example.net", "Ada")], complete=False)
    assert result.status == "not_read"
    assert result.rows == ()
    assert result.list_sha256 == ""
