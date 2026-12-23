# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Group the reds on checks that are not required by cause (OMN-28193).

The cause rules arrive on the request and default to the node contract's.
A group is keyed on (check, cause), never on the ticket or evidence item id a
refusal names.
"""

from __future__ import annotations

from omnimarket.handlers.cause_signature import UNREAD, normalize_advisory_cause
from omnimarket.nodes.node_advisory_red_alarm_compute.models import (
    ModelAdvisoryCauseRule,
    ModelAdvisoryRedAlarmRequest,
    ModelAdvisoryRedAlarmResult,
    ModelAdvisoryRedGroup,
)


def _cause_of(text: str, causes: tuple[ModelAdvisoryCauseRule, ...]) -> str:
    """The first rule the text matches, else its normalized annotation."""
    for rule in causes:
        if any(needle in text for needle in rule.any_of):
            return rule.cause
    return normalize_advisory_cause(text) or UNREAD


class HandlerAdvisoryRedAlarm:
    """Answer the groups of one reading, and the groups at or over its threshold."""

    def handle(
        self, request: ModelAdvisoryRedAlarmRequest
    ) -> ModelAdvisoryRedAlarmResult:
        members: dict[tuple[str, str], set[str]] = {}
        required_rows = 0
        for row in request.rows:
            if row.required:
                required_rows += 1
                continue
            key = (row.check, _cause_of(row.refusal_text, request.causes))
            members.setdefault(key, set()).add(f"{row.repo}#{row.pr}")
        groups = tuple(
            sorted(
                (
                    ModelAdvisoryRedGroup(
                        check=check,
                        cause=cause,
                        count=len(refs),
                        pull_requests=tuple(sorted(refs)),
                    )
                    for (check, cause), refs in members.items()
                ),
                key=lambda group: (-group.count, group.check, group.cause),
            )
        )
        return ModelAdvisoryRedAlarmResult(
            groups=groups,
            findings=tuple(g for g in groups if g.count >= request.threshold),
            rows_read=len(request.rows),
            required_rows=required_rows,
        )
