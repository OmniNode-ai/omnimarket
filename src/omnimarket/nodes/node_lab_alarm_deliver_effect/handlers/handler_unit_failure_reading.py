# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a failed unit run says: its error line, its cause, and the host's open item for it (OMN-28112).

Pure: no I/O and no clock. The error line is the first line of the run that matches the contract's pattern, or the
run's last line when none does; a log with no run boundary gives its last matching line, the newest one. The cause
is the line with ids and numbers removed, so two runs that fail the same way share it. A failed run holds one open
item per unit and cause, which the host's owner dispatch turns into one repair lane; a successful run drops the
unit's items.
"""

from __future__ import annotations

import hashlib
import re

from omnimarket.models.agent_performance_review.model_agent_performance_review_secret_patterns import (
    mask_credentials,
)
from omnimarket.models.model_drift_open_item import (
    FAILED_UNIT_KIND,
    ModelDriftOpenItem,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.models.model_unit_failure_alarm import (
    ModelUnitEnd,
    ModelUnitFailureReading,
)

_VARYING = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b|\b[0-9a-f]{8,}\b|\d+", re.IGNORECASE
)


class HandlerUnitFailureReading:
    """``handle(request) -> reading`` for one ended unit run."""

    def handle(self, request: ModelUnitEnd) -> ModelUnitFailureReading:
        own = f"{FAILED_UNIT_KIND}:{request.unit}:"
        if request.succeeded:
            return ModelUnitFailureReading(
                error_line="",
                cause="",
                open_items=tuple(
                    i for i in request.open_items if not i.key.startswith(own)
                ),
            )
        if request.finding:
            # A finding is not a broken run: no error line and no repair order.
            return ModelUnitFailureReading(
                error_line="", cause="", open_items=request.open_items
            )
        line = self._error_line(request)
        cause = self._cause(line, request.exit_status)
        key = f"{own}{cause}"
        items = request.open_items
        if all(item.key != key for item in items):
            items = (
                *items,
                ModelDriftOpenItem(
                    host=request.host,
                    key=key,
                    kind=FAILED_UNIT_KIND,
                    declared=f"{request.unit} ends its run successfully",
                    observed=line or f"exit status {request.exit_status}",
                    first_seen_at=request.now,
                    bound_seconds=0,
                    verdict="DRIFT",
                ),
            )
        return ModelUnitFailureReading(error_line=line, cause=cause, open_items=items)

    @staticmethod
    def _error_line(request: ModelUnitEnd) -> str:
        lines = [line.strip() for line in request.log_text.splitlines() if line.strip()]
        if not lines:
            return ""
        pattern = re.compile(request.config.error_line_pattern, re.IGNORECASE)
        matching = [line for line in lines if pattern.search(line)]
        chosen = (
            (matching[0] if request.bounded else matching[-1])
            if matching
            else lines[-1]
        )
        # Masked whole, then cut: a cut through a credential would leave a part no pattern knows.
        return mask_credentials(chosen)[: request.config.error_line_limit]

    @staticmethod
    def _cause(line: str, exit_status: str) -> str:
        said = _VARYING.sub("", line.lower()) if line else f"exit status {exit_status}"
        return hashlib.sha256(" ".join(said.split()).encode("utf-8")).hexdigest()[:8]


__all__ = ["HandlerUnitFailureReading"]
