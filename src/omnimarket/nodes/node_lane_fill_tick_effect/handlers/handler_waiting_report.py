# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which lines a fill pass tells its parent lane about, as one MSG row, once per line and reason (OMN-28116)."""

from __future__ import annotations

import re
from datetime import UTC
from uuid import NAMESPACE_URL, uuid5

from omnimarket.nodes.node_lane_fill_tick_effect.models.model_waiting_report import (
    ModelWaitingLine,
    ModelWaitingReportPlan,
    ModelWaitingReportRequest,
)

_REASON_CHARS = 120
#: Text the ledger refuses in a MSG; a runner's refusal may quote it.
_CONSENT_SHAPED = re.compile(
    r"APPROVED SCOPE|OUT OF SCOPE|OPERATOR-CONSENT|ROTATION-CONSENT|approved_by=|consent=",
    re.IGNORECASE,
)


def _said(reason: str) -> str:
    one_line = " ".join(reason.replace("|", "/").split())
    return _CONSENT_SHAPED.sub("[marker]", one_line)[:_REASON_CHARS]


def line_key(line: ModelWaitingLine) -> str:
    """The line and its reason. Digits are dropped, so a reason that carries a time or a count is one reason."""
    return f"{line.lane}:{re.sub(r'[0-9]+', '#', _said(line.reason))}"


class HandlerWaitingReport:
    """Pure: the lines read in, one MSG row out."""

    def handle(self, request: ModelWaitingReportRequest) -> ModelWaitingReportPlan:
        due = [
            *request.closed,
            *(
                line
                for line in request.waiting
                if request.nothing_placed
                or (line.p0 and (line.age_s is None or line.age_s > request.p0_after_s))
            ),
        ]
        sent = set(request.sent)
        new: dict[str, ModelWaitingLine] = {}
        for line in due:
            if line_key(line) not in sent:
                new.setdefault(line_key(line), line)
        if not new:
            return ModelWaitingReportPlan()
        stamp = request.at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        first = request.first_placement_after_s
        spent = (
            f"first_placement_after_s={first}"
            if first is not None
            else f"first_placement_after_s=not-started | spent_s={request.spent_s}"
        )
        named = "; ".join(
            f"{line.lane} age={'unknown' if line.age_s is None else f'{line.age_s}s'} reason={_said(line.reason)}"
            for line in new.values()
        )
        return ModelWaitingReportPlan(
            row=(
                f"{stamp} | MSG | from={request.sender} | to={request.parent} "
                f"| id={stamp}-{request.sender} | {spent} | waiting report: {named}"
            ),
            request_id=str(
                uuid5(NAMESPACE_URL, "onex:fill-waiting:" + "\n".join(sorted(new)))
            ),
            keys=tuple(new),
            lanes=tuple(line.lane for line in new.values()),
        )


__all__ = ["HandlerWaitingReport", "line_key"]
