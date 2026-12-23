# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Orchestrate one offline evaluation: check the manifest, run arms, report."""

from __future__ import annotations

from omnimarket.nodes.node_record_summary_eval_orchestrator.handlers.matrix import (
    matrix_refusals,
    run_fake_arms,
    set_refusals,
)
from omnimarket.nodes.node_record_summary_eval_orchestrator.handlers.report import (
    build_report,
    render_markdown,
)
from omnimarket.nodes.node_record_summary_eval_orchestrator.models.model_record_summary_eval_request import (
    ModelRecordSummaryEvalRequest,
)
from omnimarket.nodes.node_record_summary_eval_orchestrator.models.model_record_summary_eval_result import (
    ModelRecordSummaryEvalResult,
)


class HandlerRecordSummaryEval:
    """Calls no model: cells are supplied, or come from the arms' fake scripts."""

    def handle(
        self, request: ModelRecordSummaryEvalRequest
    ) -> ModelRecordSummaryEvalResult:
        refusals = set_refusals(request)
        cells = list(request.cells)
        if not refusals and not cells:
            cells, refusals = run_fake_arms(request)
        refusals = refusals or matrix_refusals(request, cells)
        if refusals:
            return ModelRecordSummaryEvalResult(
                correlation_id=request.correlation_id,
                status="refused",
                refusals=tuple(refusals),
                report=None,
                markdown=None,
            )
        report = build_report(request, cells)
        return ModelRecordSummaryEvalResult(
            correlation_id=request.correlation_id,
            status="completed",
            refusals=(),
            report=report,
            markdown=render_markdown(report),
        )
