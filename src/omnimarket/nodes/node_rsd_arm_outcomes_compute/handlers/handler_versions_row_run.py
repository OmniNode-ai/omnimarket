# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the daily tick sends and what it records about it (OMN-28582). The tick does the reading and writing."""

from __future__ import annotations

import json
from uuid import NAMESPACE_URL, uuid5

from omnimarket.handlers.rsd_versions_row import rsd_versions_row
from omnimarket.models.model_versions_row_delivery import DeliveryFacts
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome
from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_versions_row_run import (
    ModelVersionsRowDecided,
    ModelVersionsRowPlan,
    ModelVersionsRowPlanRequest,
    ModelVersionsRowRun,
    ModelVersionsRowRunRecord,
)


class HandlerVersionsRowRun:
    """The plan of a send, the facts the delivery decision is asked with, and the record of its answer."""

    def plan(self, request: ModelVersionsRowPlanRequest) -> ModelVersionsRowPlan:
        row = rsd_versions_row(request.printed.splitlines(), request.lane, request.at)
        command = request.environ.get(request.command_env, "").strip()
        host = request.environ.get(request.host_env, "").strip()
        asked_id = None
        if row and command and host:
            asked_id = str(uuid5(NAMESPACE_URL, f"onex:rsd-versions:{row}"))
        return ModelVersionsRowPlan(
            row=row, command=command, host=host, asked_id=asked_id
        )

    def facts(self, run: ModelVersionsRowRun) -> DeliveryFacts:
        plan = run.plan
        answer = run.outcome or ModelAppendOutcome(status="error")
        texts = (
            run.error,
            answer.message,
            answer.receiver_text,
            answer.captured_text,
        )
        return DeliveryFacts(
            report_code=run.report_code,
            row_present=bool(plan.row),
            command_present=bool(plan.command),
            host_present=bool(plan.host),
            receipt_status=answer.receipt_status,
            append_message="\n".join(text for text in texts if text) or None,
            asked_id=plan.asked_id,
            receipt_id=answer.receipt_id,
            ended=answer.ended,
        )

    def handle(self, request: ModelVersionsRowDecided) -> ModelVersionsRowRunRecord:
        run, delivery = request.run, request.delivery
        plan = run.plan
        answer = run.outcome or ModelAppendOutcome(status="error")
        exit_code = run.report_code or (
            0 if delivery.delivered else run.undelivered_exit_code
        )
        # The row that landed carries the earlier attempt's id when the receipt names one.
        landed_id = answer.reused_request_id or answer.receipt_id
        evidence = {
            "ran_at": run.ran_at,
            "exit_code": exit_code,
            "report": str(run.report) if run.report else None,
            "delivery": {
                "state": delivery.state,
                "reason": delivery.reason,
                "requested_id": plan.asked_id or "",
                "effective_id": landed_id if delivery.delivered else "",
                "receiver_text": answer.receiver_text or "",
                "ended": answer.ended or "",
            },
        }
        said = "written" if delivery.delivered else "not written"
        return ModelVersionsRowRunRecord(
            exit_code=exit_code,
            evidence=json.dumps(evidence) + "\n",
            line=f"rsd versions row {said}: {delivery.state}, ended {answer.ended or 'none'}: "
            f"{' | '.join(delivery.reason.splitlines())}\n",
        )
