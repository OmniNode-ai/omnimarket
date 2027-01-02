# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure handler for the meeting contact filter compute node."""

from __future__ import annotations

from omnimarket.models.meeting_contacts.model_meeting_contact_candidate import (
    ModelMeetingContactCandidate,
)
from omnimarket.nodes.node_meeting_contact_filter_compute.models.model_meeting_contact_filter_request import (
    ModelMeetingContactFilterRequest,
)
from omnimarket.nodes.node_meeting_contact_filter_compute.models.model_meeting_contact_filter_result import (
    ModelMeetingContactFilterResult,
)

_SKIP_DOMAINS = frozenset({"resource.calendar.google.com", "group.calendar.google.com"})


class HandlerMeetingContactFilterCompute:
    """Filter meeting attendees to outside contact candidates."""

    def handle(
        self, request: ModelMeetingContactFilterRequest
    ) -> ModelMeetingContactFilterResult:
        if not request.attendees_read_complete:
            return ModelMeetingContactFilterResult(status="not_read", candidates=())
        company_domain = request.company_domain.strip().lower()
        operator_email = request.operator_email.strip().lower()
        names_by_email: dict[str, list[str]] = {}
        for attendee in request.attendees:
            if attendee.response_status == "declined":
                continue
            if attendee.is_resource or attendee.is_group:
                continue
            email = attendee.email.strip().lower()
            if email.count("@") != 1:
                continue
            local, domain = email.split("@")
            if not local or not domain:
                continue
            if domain == company_domain or domain in _SKIP_DOMAINS:
                continue
            if email == operator_email:
                continue
            names_by_email.setdefault(email, []).append(attendee.display_name.strip())
        candidates: list[ModelMeetingContactCandidate] = []
        for email in sorted(names_by_email):
            display_name = ""
            for name in sorted(names_by_email[email]):
                if name:
                    display_name = name
                    break
            candidates.append(
                ModelMeetingContactCandidate(email=email, display_name=display_name)
            )
        return ModelMeetingContactFilterResult(
            status="read", candidates=tuple(candidates)
        )
