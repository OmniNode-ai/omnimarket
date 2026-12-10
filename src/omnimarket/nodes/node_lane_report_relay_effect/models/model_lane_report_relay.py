# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result events of the lane report relay.

Both are pydantic models so the runtime's handler wiring can resolve the handler's
input model from its ``handle()`` annotation and validate a bus demand into it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class ModelLaneReportRelayRequest(BaseModel):
    """The lane's close-time report, carried in the event itself: no host path, no ssh target."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    host_name: str
    report_text: str
    now: datetime | None = None


class ModelLaneReportRelayResult(BaseModel):
    """The report as a document: ``document_id`` is what a brief cites and a projection serves."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str | None = None
    lane: str | None = None
    report_name: str | None = None
    report_text: str | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump()

    @property
    def line(self) -> str:
        return f"document_id={self.document_id} error={self.error}"
