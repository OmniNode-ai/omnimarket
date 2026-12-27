# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Report degraded Hostile Reviewer heads to the orchestrator (OMN-20910).

A ``degraded_quorum`` head the reviewer could not judge (see ``node_landing_hostile_review_compute``) is escalated once
per head by a ledger MSG. The head's mark is written ahead with the state; a MSG that fails gives it back here and the
state is rewritten, so the next pass reports that head again."""

from __future__ import annotations

from typing import Any

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.nodes.node_landing_hostile_report_effect.models.model_landing_hostile_report import (
    ModelLandingHostileReportRequest,
    ModelLandingHostileReportResult,
)
from omnimarket.nodes.node_landing_hostile_report_effect.protocols.protocol_hostile_report import (
    ProtocolHostileReportPort,
)

MESSAGE = (
    "{now} | MSG | from=landing-controller | id={now}-landing-controller-{slug} | to={to} | ticket=OMN-20910 | pr={pr} | "
    "head={head} | kind=reviewer | the Hostile Reviewer could not give a verdict on {pr} at head {short_head}: {verdict}, "
    "with reviewer runs in flight {in_flight} of {slots} slots. This is reviewer availability, not code: no fix worker "
    "is sent, and the controller reruns the reviewer when a slot is free"
)


def message(
    now: str,
    to: str,
    pr: str,
    head: str,
    verdict: str | None,
    in_flight: int,
    slots: int,
) -> str:
    """The ledger MSG that reports an escalated head to the orchestrator."""
    return MESSAGE.format(
        now=now,
        to=to,
        pr=pr,
        head=head,
        short_head=head[:12],
        verdict=verdict or "unread",
        in_flight=in_flight,
        slots=slots,
        slug=pr.rpartition("/")[2].replace("#", "-"),
    )


class HandlerLandingHostileReport:
    """Append the MSGs through the ledger append, the clock, the recipient lookup and the state write of the report port."""

    def __init__(self, container: ModelONEXContainer) -> None:
        key: Any = ProtocolHostileReportPort
        port: ProtocolHostileReportPort = container.get_service(key)
        self._ledger_append = port.ledger_append
        self._stamp = port.stamp
        self._orchestrator_lane = port.orchestrator_lane
        self._sidecar_merge = port.sidecar_merge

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
