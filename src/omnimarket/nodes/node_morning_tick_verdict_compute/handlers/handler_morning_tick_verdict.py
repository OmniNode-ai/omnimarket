# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerMorningTickVerdict: the tick's verdict on one fire, from its declared reader.

``handle(request: ModelTickVerdictRequest) -> ModelTickVerdictResult``. No clock, no I/O:
the caller has read the run log, the result file and the receipt and hands them over as
evidence (OMN-20689).

The old tick receipted ``completed`` whenever the child exited 0, and three readers it did
have passed through when their channel was absent. Here every workflow names one reader in
the policy table:

* ``workflow-result-file``: the Workflow result file. Absent or unreadable is
  ``result_invalid`` (65); a ``status: failed`` header is ``failed`` (70); a truncation
  marker is ``degraded`` (70).
* ``node-json-receipt``: the node's final JSON receipt (the ground-state exemplar).
* ``status-line``: the node's final ``<prefix> | <status> ...`` line; a stale serve or a
  partial write is ``degraded``, a failed one ``failed``, no line ``result_invalid``.
* ``tick-result-json``: the hourly tick's result JSON; absent is ``result_invalid``.
* ``adoption-log``: the adoption run's ``ADOPTION:`` result line.
* ``exit-code``: the exit code is the verdict, for a stated reason.

A workflow absent from the table is refused (78) before it runs.
"""

from __future__ import annotations

import re

from omnimarket.models.morning_tick.model_tick_verdict import (
    ModelTickEvidence,
    ModelTickVerdictRequest,
    ModelTickVerdictResult,
    ModelVerdictPolicy,
    ModelVerdictReader,
)

__all__: list[str] = ["HandlerMorningTickVerdict", "unresolved_workflows"]

_ERRORS_COUNT = re.compile(r"\berrors=(\d+)(?=\s|$)")


def unresolved_workflows(
    names: tuple[str, ...] | list[str], policy: ModelVerdictPolicy
) -> list[str]:
    """The names that no row of the reader table resolves (the plist ratchet's seam)."""
    return sorted(name for name in names if name not in policy.readers)


def _result(
    request: ModelTickVerdictRequest,
    row: ModelVerdictReader | None,
    **changes: object,
) -> ModelTickVerdictResult:
    base: dict[str, object] = {
        "phase": request.phase,
        "exit": request.exit,
        "reader": row.kind if row else "none",
    }
    base.update(changes)
    return ModelTickVerdictResult.model_validate(base)


class HandlerMorningTickVerdict:
    """Pure judge of one fire (no clock, no I/O)."""

    def handle(self, request: ModelTickVerdictRequest) -> ModelTickVerdictResult:
        policy = request.policy
        reader = policy.readers.get(request.workflow)
        if request.selftest:
            return _result(request, reader, reader="selftest")
        if reader is None:
            return _result(
                request,
                None,
                phase="refused",
                exit=policy.refused_exit,
                refused=True,
                notice_line=(
                    f"{request.workflow} refused: no verdict reader is declared for it "
                    "in the reader table"
                ),
            )
        evidence = request.evidence
        outcome = self._read(request, reader, evidence)
        if outcome.phase == "completed" and outcome.exit == 0:
            outcome = self._log_marker(request, reader, evidence, outcome)
        return outcome

    def _invalid(
        self,
        request: ModelTickVerdictRequest,
        reader: ModelVerdictReader,
        slug: str,
        said: str,
        channel: str,
    ) -> ModelTickVerdictResult:
        return _result(
            request,
            reader,
            phase="result_invalid",
            exit=request.policy.invalid_exit,
            degraded_class=slug,
            result_channel=channel,
            notice_line=f"{request.workflow} result_invalid: class={slug}; {said}",
        )

    def _read(
        self,
        request: ModelTickVerdictRequest,
        reader: ModelVerdictReader,
        evidence: ModelTickEvidence,
    ) -> ModelTickVerdictResult:
        kind = reader.kind
        if kind == "node-json-receipt":
            return self._node_receipt(request, reader, evidence)
        if request.phase != "completed":
            return _result(request, reader)
        if kind == "workflow-result-file":
            return self._workflow_file(request, reader, evidence)
        if kind == "status-line":
            return self._status_line(request, reader, evidence)
        if kind == "tick-result-json":
            return self._tick_result(request, reader, evidence)
        if kind == "adoption-log":
            return self._adoption(request, reader, evidence)
        return _result(request, reader)

    def _workflow_file(
        self,
        request: ModelTickVerdictRequest,
        reader: ModelVerdictReader,
        evidence: ModelTickEvidence,
    ) -> ModelTickVerdictResult:
        policy = request.policy
        if evidence.truncated_marker_seen:
            return _result(
                request,
                reader,
                phase="degraded",
                exit=policy.degraded_exit,
                degraded_class="workflow-result-truncated",
                result_truncated=True,
                notice_line=(
                    f"{request.workflow} degraded: class=workflow-result-truncated; "
                    "the Workflow result was cut before the agent read it and no summary was built"
                ),
            )
        if evidence.result_file_state == "absent":
            return self._invalid(
                request,
                reader,
                "workflow-result-absent",
                "the fire exited 0 but wrote no Workflow result file",
                "absent",
            )
        if evidence.result_file_state == "unreadable":
            return self._invalid(
                request,
                reader,
                "workflow-result-unreadable",
                "the Workflow result file could not be read",
                "invalid",
            )
        if evidence.result_file_failed_header:
            return _result(
                request,
                reader,
                phase="failed",
                exit=policy.degraded_exit,
                degraded_class="workflow-failed",
                result_channel="read",
                notice_line=f"{request.workflow} failed: workflow status=failed in the result file header",
            )
        return _result(request, reader, result_channel="read")

    def _node_receipt(
        self,
        request: ModelTickVerdictRequest,
        reader: ModelVerdictReader,
        evidence: ModelTickEvidence,
    ) -> ModelTickVerdictResult:
        if request.phase not in ("completed", "failed"):
            return _result(request, reader)
        slug, said = self._receipt_slug(reader, evidence)
        if request.phase == "completed":
            if slug == "success":
                return _result(request, reader, result_channel="read")
            return self._invalid(request, reader, slug, said, "invalid")
        return _result(
            request,
            reader,
            result_channel="absent" if slug == "no-receipt" else "read",
            degraded_class=slug,
            notice_line=f"{request.workflow} failed: exit={request.exit}; {said}",
        )

    @staticmethod
    def _receipt_slug(
        reader: ModelVerdictReader, evidence: ModelTickEvidence
    ) -> tuple[str, str]:
        value = evidence.receipt
        if value is None or value.get("node_name") != reader.node_name:
            return "no-receipt", "the node printed no receipt"
        status, code = value.get("status"), value.get("exit_code")
        result = value.get("result")
        error = result.get("error") if isinstance(result, dict) else None
        said = f"node receipt status={status} exit={code}"
        if isinstance(error, str) and error.strip():
            said += " error=" + " ".join(error.split())[:200]
        if status != "success" or type(code) is not int or code != 0:
            return "receipt-not-success", said
        if not isinstance(result, dict) or result.get("date") != evidence.run_date:
            return (
                "receipt-wrong-date",
                said + f"; result date is not {evidence.run_date}",
            )
        if not isinstance(result.get("goal"), dict):
            return "receipt-no-goal", said + "; result carries no goal"
        return "success", said

    def _status_line(
        self,
        request: ModelTickVerdictRequest,
        reader: ModelVerdictReader,
        evidence: ModelTickEvidence,
    ) -> ModelTickVerdictResult:
        policy = request.policy
        line = evidence.status_line
        match = (
            re.match(rf"^{re.escape(reader.line_prefix)} \| (\S+)", line)
            if line
            else None
        )
        if line is None or match is None:
            return self._invalid(
                request,
                reader,
                "no-status-line",
                f"the run printed no '{reader.line_prefix} | <status>' line",
                "absent",
            )
        status = match.group(1)
        said = " ".join(line.split())[:300]
        if status in reader.ok_statuses:
            return _result(request, reader, result_channel="read")
        if status in reader.degraded_statuses:
            return _result(
                request,
                reader,
                phase="degraded",
                exit=policy.degraded_exit,
                degraded_class=status,
                result_channel="read",
                notice_line=f"{request.workflow} degraded: class={status}; {said}",
            )
        if status == "failed":
            return _result(
                request,
                reader,
                phase="failed",
                exit=policy.degraded_exit,
                degraded_class="failed",
                result_channel="read",
                notice_line=f"{request.workflow} failed: {said}",
            )
        return self._invalid(
            request,
            reader,
            "unknown-status",
            f"unknown status {status!r}: {said}",
            "invalid",
        )

    def _tick_result(
        self,
        request: ModelTickVerdictRequest,
        reader: ModelVerdictReader,
        evidence: ModelTickEvidence,
    ) -> ModelTickVerdictResult:
        policy = request.policy
        if evidence.tick_result_state == "absent":
            return self._invalid(
                request,
                reader,
                "tick-result-absent",
                "the tick wrote no result JSON for this fire",
                "absent",
            )
        phase = evidence.tick_result_phase
        cls = evidence.tick_result_class
        unreadable = evidence.tick_result_state != "read" or phase not in (
            "completed",
            "degraded",
        )
        if unreadable or (phase == "degraded" and not cls):
            return self._invalid(
                request,
                reader,
                "tick-result-invalid",
                "the tick's result JSON is not the contract",
                "invalid",
            )
        if phase == "degraded":
            return _result(
                request,
                reader,
                phase="degraded",
                exit=policy.degraded_exit,
                degraded_class=cls,
                result_channel="read",
                notice_line=f"{request.workflow} degraded: class={cls}",
            )
        return _result(request, reader, result_channel="read")

    def _adoption(
        self,
        request: ModelTickVerdictRequest,
        reader: ModelVerdictReader,
        evidence: ModelTickEvidence,
    ) -> ModelTickVerdictResult:
        policy = request.policy
        lines = evidence.adoption_lines
        results = [x for x in lines if x.startswith("ADOPTION: prs=")]
        failures = [x for x in lines if x.startswith("ADOPTION-ERROR")]
        reds = [x for x in lines if x.startswith("ADOPTION-RED")]
        if not results:
            if (
                not reds
                and not failures
                and any(x.startswith("ADOPTION: BUSY") for x in lines)
            ):
                return _result(request, reader, result_channel="busy")
            said = "adopt-merged result invalid: no ADOPTION: result line"
            if failures:
                said += f"; {failures[0]}"
            return self._invalid(request, reader, "no-result-line", said, "invalid")
        result = results[-1]
        match = _ERRORS_COUNT.search(result)
        if match is None:
            return self._invalid(
                request,
                reader,
                "no-errors-count",
                f"adopt-merged result invalid: no errors= count in: {result}",
                "invalid",
            )
        if failures and int(match.group(1)) == 0:
            return self._invalid(
                request,
                reader,
                "errors-uncounted",
                f"adopt-merged result invalid: errors=0 beside {failures[0]}",
                "invalid",
            )
        if reds:
            return _result(
                request,
                reader,
                phase="degraded",
                exit=policy.degraded_exit,
                degraded_class="plugin-update-refused",
                result_channel="read",
                notice_line=f"{request.workflow} degraded: class=plugin-update-refused; {reds[0]}",
            )
        return _result(request, reader, result_channel="read")

    @staticmethod
    def _log_marker(
        request: ModelTickVerdictRequest,
        reader: ModelVerdictReader,
        evidence: ModelTickEvidence,
        outcome: ModelTickVerdictResult,
    ) -> ModelTickVerdictResult:
        if reader.kind == "adoption-log" or not evidence.log_failure_line:
            return outcome
        return outcome.model_copy(
            update={
                "phase": "failed",
                "exit": request.policy.degraded_exit,
                "degraded_class": "log-shows-failure",
                "notice_line": (
                    f"{request.workflow} failed: the run log shows a failure although "
                    f"the process exited 0: {evidence.log_failure_line}"
                ),
            }
        )
