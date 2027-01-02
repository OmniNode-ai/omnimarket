# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide whether a nightly rung eval failed.

It fails when a cell of the fail window is missing, and when a night of that
window has an error row and no passed or failed row: every cell is present, but
no rung answered. An unresolved row is not a call.
"""

import json
import sys
from datetime import timedelta

from omnimarket.delegation.rung_eval.missing_nights import (
    detect_missing_nights,
    format_report,
)
from omnimarket.delegation.rung_eval.models import EnumRungEvalStatus
from omnimarket.nodes.node_rung_eval_verdict_compute.models.model_rung_eval_verdict import (
    ModelRungEvalVerdictRequest,
    ModelRungEvalVerdictResult,
)

_ANSWERED = (EnumRungEvalStatus.PASSED, EnumRungEvalStatus.FAILED)


class HandlerRungEvalVerdict:
    """Pure compute over the rows of the table."""

    def handle(
        self, request: ModelRungEvalVerdictRequest
    ) -> ModelRungEvalVerdictResult:
        gaps = []
        if request.window_days is not None:
            gaps = detect_missing_nights(
                request.rows,
                request.rungs,
                request.cases,
                request.through,
                request.window_days,
            )
        start = request.through
        if request.fail_window_days is not None:
            start -= timedelta(days=request.fail_window_days - 1)
        recent = [r for r in request.rows if start <= r.night <= request.through]
        errored = {r.night for r in recent if r.status is EnumRungEvalStatus.ERROR}
        answered = {r.night for r in recent if r.status in _ANSWERED}
        unanswered = sorted(errored - answered)
        failed = [gap for gap in gaps if start <= gap.night]
        return ModelRungEvalVerdictResult(
            report=format_report(gaps),
            notice="\n".join(
                f"UNANSWERED {night.isoformat()}: every call failed and no rung answered"
                for night in unanswered
            ),
            exit_code=1 if failed or unanswered else 0,
        )

    def receipt_answer(self, stdout: str) -> dict[str, object]:
        """The answer in what ``onex delegate --json`` printed for one call.

        A deployed-lane receipt keeps it at ``result.terminal_payload.payload``;
        a flat receipt keeps it on ``result``.
        """
        for line in reversed(stdout.splitlines()):
            if not line.startswith("{"):
                continue
            try:
                receipt = json.loads(line)
            except ValueError:
                continue
            result = receipt.get("result") if isinstance(receipt, dict) else None
            if not isinstance(result, dict):
                continue
            terminal = result.get("terminal_payload")
            payload = terminal.get("payload") if isinstance(terminal, dict) else None
            for answer in (payload, result):
                if isinstance(answer, dict) and "response" in answer:
                    return answer
        raise ValueError("onex delegate printed no receipt with a response")

    def exit_status(self, **fields: object) -> int:
        """The runner's call: report on stdout, notice on stderr, status returned.

        Each stdout line is counted as a missing cell by the scheduled unit, so
        the notice never goes there.
        """
        verdict = self.handle(ModelRungEvalVerdictRequest.model_validate(fields))
        if verdict.report:
            sys.stdout.write(f"{verdict.report}\n")
        if verdict.notice:
            sys.stderr.write(f"{verdict.notice}\n")
        return verdict.exit_code
