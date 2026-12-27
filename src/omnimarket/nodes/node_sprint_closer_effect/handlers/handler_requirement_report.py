# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The requirement_report operation: a ticket text in, the closer's reading out (OMN-28564).

It reads with the closer's own ``read_requirements`` and ``parse_falsifiers`` and refuses nothing.
A reader that raises is reported as unavailable, never as a ticket with nothing to read.
"""

from __future__ import annotations

from omnimarket.models.model_requirement_report import (
    EnumRequirementReportStatus,
    ModelRequirementReport,
    ModelRequirementReportRequest,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    parse_falsifiers,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_requirements import (
    read_requirements,
    report_requirements,
)


class HandlerRequirementReport:
    """Report what the closer reads in one ticket text."""

    def handle(self, request: ModelRequirementReportRequest) -> ModelRequirementReport:
        try:
            return report_requirements(
                request.ticket_text,
                read_requirements,
                parse_falsifiers,
            )
        except Exception as exc:
            return ModelRequirementReport(
                status=EnumRequirementReportStatus.READER_UNAVAILABLE,
                unavailable_reason=type(exc).__name__,
            )


__all__ = ["HandlerRequirementReport"]
