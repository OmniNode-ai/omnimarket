# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC1 of OMN-28994: outside people once each; an unread page is not "no contacts". Made-up data."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_meeting_contact_filter_compute.handlers.handler_meeting_contact_filter_compute import (
    HandlerMeetingContactFilterCompute,
)
from omnimarket.nodes.node_meeting_contact_filter_compute.models.model_meeting_contact_filter_request import (
    ModelMeetingAttendee,
    ModelMeetingContactFilterRequest,
)


def _run(*attendees: ModelMeetingAttendee, complete: bool = True):
    return HandlerMeetingContactFilterCompute().handle(
        ModelMeetingContactFilterRequest(
            attendees=attendees,
            company_domain="Example.com",
            operator_email="Op@Operator.example.org",
            attendees_read_complete=complete,
        )
    )


def _a(email: str, **kw: object) -> ModelMeetingAttendee:
    return ModelMeetingAttendee.model_validate({"email": email, **kw})


@pytest.mark.unit
def test_keeps_only_outside_people_once_each_sorted() -> None:
    result = _run(
        _a("zed@outside.example.net", display_name="Zed One"),
        _a(" Amy@Outside.Example.Net ", display_name=""),
        _a("amy@outside.example.net", display_name="Amy Two"),
        _a("colleague@EXAMPLE.com"),
        _a("op@operator.example.org"),
        _a("room1@outside.example.net", is_resource=True),
        _a("c_123@resource.calendar.google.com"),
        _a("team@outside.example.net", is_group=True),
        _a("x123@group.calendar.google.com"),
        _a("no@outside.example.net", response_status="declined"),
        _a(""),
        _a("not-an-address"),
    )
    assert result.status == "read"
    assert [c.email for c in result.candidates] == [
        "amy@outside.example.net",
        "zed@outside.example.net",
    ]
    assert [c.display_name for c in result.candidates] == ["Amy Two", "Zed One"]


@pytest.mark.unit
def test_subdomain_of_outside_name_is_not_the_company_domain() -> None:
    result = _run(_a("a@notexample.com"), _a("b@example.com.other.net"))
    assert [c.email for c in result.candidates] == [
        "a@notexample.com",
        "b@example.com.other.net",
    ]


@pytest.mark.unit
def test_declined_in_one_meeting_accepted_in_another_is_kept() -> None:
    result = _run(
        _a("amy@outside.example.net", response_status="declined"),
        _a("amy@outside.example.net", response_status="accepted"),
    )
    assert [c.email for c in result.candidates] == ["amy@outside.example.net"]


@pytest.mark.unit
def test_unread_page_is_not_read_and_carries_no_candidates() -> None:
    result = _run(_a("zed@outside.example.net"), complete=False)
    assert result.status == "not_read"
    assert result.candidates == ()


@pytest.mark.unit
def test_complete_empty_reading_is_read() -> None:
    result = _run()
    assert result.status == "read"
    assert result.candidates == ()
