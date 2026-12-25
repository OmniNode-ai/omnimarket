# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane-report projection: the read path for a report a brief cites by document id.

It is fed only by the typed result events of the relay (``lane-report-relay-completed``), so a reader on any host
sees a report published on any other with no file shared between them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class LaneReportMissingError(LookupError):
    """The cited document id is not in the projection."""


class ProjectionLaneReports:
    def __init__(self) -> None:
        self._documents: dict[str, str] = {}

    def apply(self, event: Mapping[str, Any]) -> bool:
        """Apply one result event; an errored or incomplete event changes nothing. True when it stored a document."""
        document_id = event.get("document_id")
        text = event.get("report_text")
        if event.get("error") or not document_id or text is None:
            return False
        self._documents.setdefault(str(document_id), str(text))
        return True

    def read(self, document_id: str) -> str | None:
        return self._documents.get(document_id)

    def document_ids(self) -> list[str]:
        return sorted(self._documents)


def attach_report(projection: ProjectionLaneReports, document_id: str) -> str:
    """The report text a brief's document id names; raises ``LaneReportMissingError`` when the bus has none."""
    text = projection.read(document_id)
    if text is None:
        raise LaneReportMissingError(
            f"no lane report document {document_id} in the projection"
        )
    return text
