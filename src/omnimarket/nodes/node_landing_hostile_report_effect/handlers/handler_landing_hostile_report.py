# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Report degraded Hostile Reviewer heads to the orchestrator (OMN-20910).

A ``degraded_quorum`` head the reviewer could not judge (see ``node_landing_hostile_review_compute``) is escalated once
per head by a ledger MSG. The head's mark is written ahead with the state; a MSG that fails gives it back here and the
state is rewritten, so the next pass reports that head again."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from omnimarket.nodes.node_landing_hostile_report_effect.models.model_landing_hostile_report import (
    ModelLandingHostileReportRequest,
    ModelLandingHostileReportResult,
)
from omnimarket.nodes.node_landing_hostile_review_compute.handlers.handler_landing_hostile_review import (
    message,
)


class HandlerLandingHostileReport:
    """Append the MSGs through the ledger append, the clock, the recipient lookup and the state write handed in."""

    def __init__(
        self,
        ledger_append: Callable[[str], tuple[bool, str]],
        stamp: Callable[[], str],
        orchestrator_lane: Callable[[], str],
        sidecar_merge: Callable[[dict[str, Any]], None],
    ) -> None:
        self._ledger_append = ledger_append
        self._stamp = stamp
        self._orchestrator_lane = orchestrator_lane
        self._sidecar_merge = sidecar_merge

    def handle(
        self, request: ModelLandingHostileReportRequest
    ) -> ModelLandingHostileReportResult:
        rows: list[dict[str, Any]] = []
        memory = {k: dict(v) for k, v in request.memory.items()}
        for short, now in sorted(request.hostile_now.items()):
            if not now.get("report"):
                continue
            head = now["head_sha"]
            ok, err = self._ledger_append(
                message(
                    self._stamp(),
                    self._orchestrator_lane(),
                    request.node_keys[short],
                    head,
                    now["verdict"],
                    request.in_flight,
                    request.slots,
                )
            )
            memory[short]["reported_head"] = head if ok else None
            rows.append(
                {
                    "kind": "hostile_reviewer_escalated",
                    "subject": short,
                    "head_sha": head,
                    "lease_id": None,
                    "outcome": "reported" if ok else "failed",
                    "detail": err,
                    "elapsed_s": 0.0,
                }
            )
        if not all(r["outcome"] == "reported" for r in rows):
            self._sidecar_merge({"hostile_review": memory})
        return ModelLandingHostileReportResult(rows=rows, memory=memory)
