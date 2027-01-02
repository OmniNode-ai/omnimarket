# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Map a delegation terminal to one canonical append request."""

import json
import re
from collections.abc import Mapping
from datetime import UTC
from typing import Literal
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5

from omnibase_core.enums.enum_delegation_terminal_failure_cause import (
    EnumDelegationTerminalFailureCause,
)
from omnibase_core.enums.enum_delegation_traffic_class import EnumDelegationTrafficClass

from omnimarket.models.boundary_failure_terminal import (
    PUBLISHER_MALFORMED_FAILURE_CLASS,
)
from omnimarket.models.delegation.delegation_caller_lane import caller_lane_refusal
from omnimarket.models.delegation.delegation_failed_check_names import (
    failed_check_names,
)
from omnimarket.models.delegation.delegation_ticket_id import ticket_id_refusal
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    resolve_terminal_failure_cause,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
    terminal_event_time,
)
from omnimarket.models.model_code_job_event import (
    ModelCodeJobPlanned,
    ModelCodeJobTraced,
)
from omnimarket.models.work_ledger_append import ModelWorkLedgerAppendRequest
from omnimarket.nodes.node_work_ledger_delegation_mirror.models.model_delegation_ledger_reason import (
    ModelDelegationLedgerReason,
)
from omnimarket.projection.tenant_registry_resolution import parse_tenant_uuid

_LEADING_CODE = re.compile(r"([a-z][a-z0-9]*(?:_[a-z0-9]+)+):")
# The inference effect's own words for a call stopped at its limit.
_PROVIDER_LIMIT = re.compile(
    r"provider call timed out after [0-9.]+s against a resolved timeout of ([0-9]+(?:\.[0-9]+)?)s"
)
# The delegation orchestrator's words for a run its request time limit ended.
_REQUEST_LIMIT = re.compile(r"the request time limit of ([0-9]+)s passed")


class HandlerWorkLedgerDelegationMirror:
    """Definition-B compute: no file, clock, bus or model calls."""

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["COMPUTE"]:
        return "COMPUTE"

    def handle_payload(
        self,
        payload: Mapping[str, object],
        *,
        completed_topic: bool,
        command_topic: str,
    ) -> ModelWorkLedgerAppendRequest:
        """Recognize a command refusal before validating ordinary run fields."""
        if payload.get("kind") == "code_job_traced":
            traced_payload = {k: v for k, v in payload.items() if k != "_envelope"}
            return self._code_job_row(ModelCodeJobTraced.model_validate(traced_payload))
        if "number_of_parts" in payload:
            # Only the planned event of a code job has parts and no kind.
            planned = {k: v for k, v in payload.items() if k != "_envelope"}
            return self._planned_row(ModelCodeJobPlanned.model_validate(planned))
        status = payload.get("status")
        if (status == "completed") != completed_topic:
            raise ValueError("delegation terminal status disagrees with topic")
        if status == "failed" and not payload.get("task_type"):
            failure_class = payload.get("failure_class")
            code = payload.get("failure_code")
            if (
                failure_class != PUBLISHER_MALFORMED_FAILURE_CLASS
                or payload.get("origin_topic") != command_topic
            ):
                # The host reports consume failures separately. They can share
                # a correlation with the run whose terminal still needs its row.
                detail = " ".join(
                    quote(value, safe="-_.")
                    for value in (failure_class, code)
                    if isinstance(value, str) and value.strip()
                )
                raise ValueError(
                    f"delegation boundary failure: {detail or 'missing task_type'}"
                )
            # Only the ledger needs a row. Keep the original terminal taskless
            # for the customer projection and copy no run or tenant attributes.
            refusal = ModelDelegateSkillTerminalProjection.from_payload(
                {
                    "status": "failed",
                    "correlation_id": payload.get("correlation_id"),
                    "emitted_at": terminal_event_time(payload),
                    "task_type": "unreported",
                    "attempts_count": 0,
                    "terminal_failure_cause": EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH,
                    "terminal_failure_reason": code
                    if isinstance(code, str) and code.strip()
                    else None,
                }
            )
            return self._append_request(
                refusal,
                [
                    "task_type=unreported",
                    "customer_run=false",
                    f"traffic_class={self._refusal_traffic_class(payload)}",
                ],
            )
        return self.handle(ModelDelegateSkillTerminalProjection.from_payload(payload))

    def _planned_row(self, event: ModelCodeJobPlanned) -> ModelWorkLedgerAppendRequest:
        """One ledger row of a code job that was planned and has asked no model yet.

        1. The request id is uuid5 of NAMESPACE_URL and the text
           ``onex:work-ledger:code-job-planned:`` followed by the correlation id.
        2. The row is these cells joined with " | ", in this order: the time of
           ``observed_at`` in UTC as 2026-10-09T00:10:00Z; STATUS; lane=rsd; src=rsd;
           step=code-edit-planned; run=; size=; functions=; limit=; fit=; parts=;
           req= with the request id; via=bus:delegation; RSD step planned.
        3. run= is the correlation id, size= is size_of_work, functions= is
           functions_to_write, limit= is limit_used, fit= is the fit, parts= is
           number_of_parts. A value that is None is written ``unreported``.
        4. Texts that come from the event (run, limit, fit) are percent-encoded with
           ``quote`` and the safe characters "-_.:/".
        5. The request names lane rsd, host delegation-bus and observed_at as its time.
        """
        request_id = uuid5(
            NAMESPACE_URL, "onex:work-ledger:code-job-planned:" + event.correlation_id
        )
        stamp = event.observed_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        safe = "-_.:/"
        cells = [
            stamp,
            "STATUS",
            "lane=rsd",
            "src=rsd",
            "step=code-edit-planned",
            f"run={quote(event.correlation_id, safe=safe)}",
            "size=unreported"
            if event.size_of_work is None
            else f"size={event.size_of_work}",
            "functions=unreported"
            if event.functions_to_write is None
            else f"functions={event.functions_to_write}",
            f"limit={quote(str(event.limit_used), safe=safe)}",
            f"fit={quote(str(event.fit), safe=safe)}",
            f"parts={event.number_of_parts}",
            f"req={request_id}",
            "via=bus:delegation",
            "RSD step planned",
        ]
        return ModelWorkLedgerAppendRequest(
            request_id=request_id,
            rows=" | ".join(cells),
            requested_by_lane="rsd",
            requesting_host="delegation-bus",
            requested_at=event.observed_at,
        )

    def _code_job_row(self, event: ModelCodeJobTraced) -> ModelWorkLedgerAppendRequest:
        name = "onex:work-ledger:code-job:" + event.correlation_id
        if event.segment > 1:
            # Two resumes of one receipt share the number; anything else in the event tells them apart.
            said = event.model_dump(mode="json", exclude_defaults=True)
            for key in ("emitted_at", "observed_at"):
                said[key] = getattr(event, key).astimezone(UTC).isoformat()
            name = "onex:work-ledger:code-job-segment:v1:" + json.dumps(
                said, sort_keys=True
            )
        request_id = uuid5(NAMESPACE_URL, name)
        lane = event.caller_lane
        if lane is None or caller_lane_refusal(lane) is not None:
            lane = "rsd"
        stamp = event.emitted_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        safe = "-_.:/"
        cells = [
            stamp,
            "STATUS",
            f"lane={quote(lane, safe=safe)}",
            "src=rsd",
            "step=code-edit",
            f"run={quote(event.correlation_id, safe=safe)}",
            *([f"segment={event.segment}"] if event.segment > 1 else []),
            f"outcome={quote(str(event.status), safe=safe)}",
            f"end={quote(str(event.end), safe=safe)}",
            f"parent_tests={quote(event.parent_tests, safe=safe)}",
            f"attempts={len(event.attempts)}",
            f"cut_off_calls={event.cut_off_calls}",
            f"models={self._code_job_models(event)}",
            f"tokens_in={sum(a.tokens_in for a in event.attempts)}",
            f"tokens_out={sum(a.tokens_out for a in event.attempts)}",
            f"attempt_list={self._code_job_attempt_list(event)}",
            *(
                [f"call_list={self._code_job_calls(event)}"]
                if any(a.correlation_id for a in event.attempts)
                else []
            ),
            f"checks={self._code_job_checks(event)}",
            *(
                [f"other_checks={self._code_job_others(event)}"]
                if event.other_checks
                else []
            ),
            f"req={request_id}",
            "via=bus:delegation",
        ]
        if event.ticket and ticket_id_refusal(event.ticket) is None:
            cells.append(f"ticket={quote(event.ticket, safe=safe)}")
        cells.append("RSD step ended")
        return ModelWorkLedgerAppendRequest(
            request_id=request_id,
            rows=" | ".join(cells),
            requested_by_lane=lane,
            requesting_host="delegation-bus",
            requested_at=event.emitted_at,
        )

    @staticmethod
    def _code_job_models(event: ModelCodeJobTraced) -> str:
        seen: list[str] = []
        for attempt in event.attempts:
            if attempt.model and attempt.model not in seen:
                seen.append(attempt.model)
        if not seen:
            return "unreported"
        return ",".join(quote(m, safe="-_.:/") for m in seen)

    @staticmethod
    def _code_job_attempt_list(event: ModelCodeJobTraced) -> str:
        if not event.attempts:
            return "none"
        entries = []
        for a in event.attempts:
            model = quote(a.model, safe="-_.:/") if a.model else "unreported"
            entries.append(
                ",".join(
                    [
                        str(a.attempt),
                        quote(a.run_id, safe="-_.:/") or "unreported",
                        model,
                        f"{a.tokens_in}/{a.tokens_out}",
                        quote(a.outcome, safe="-_.:/"),
                    ]
                )
            )
        return ";".join(entries)

    @staticmethod
    def _code_job_calls(event: ModelCodeJobTraced) -> str:
        """The ledger name of every model call of the job, so its rows can be found.

        1. One entry for each attempt, in the order of ``event.attempts``, joined with ``;``.
        2. An entry is the attempt's number, a comma, and its correlation id.
        3. The id is percent-encoded with ``quote`` and the safe characters "-_.:/".
        4. An attempt whose correlation id is empty is written ``unreported``.
        """
        return ";".join(
            f"{a.attempt},{quote(a.correlation_id, safe='-_.:/') or 'unreported'}"
            for a in event.attempts
        )

    @staticmethod
    def _code_job_checks(event: ModelCodeJobTraced) -> str:
        if not event.checks:
            return "none"
        return ",".join(
            f"{quote(c.name, safe='-_.:/')}:{quote(c.status, safe='-_.:/')}"
            for c in event.checks
        )

    @staticmethod
    def _code_job_others(event: ModelCodeJobTraced) -> str:
        return ",".join(
            f"{c.turn}:{quote(c.name, safe='-_.:/')}:{quote(c.status, safe='-_.:/')}"
            for c in event.other_checks
        )

    @staticmethod
    def _refusal_traffic_class(payload: Mapping[str, object]) -> str:
        """Read only a declared class, even if the rest of the request is invalid."""
        for source in (payload.get("request"), payload):
            if not isinstance(source, Mapping):
                continue
            provenance = source.get("provenance")
            if isinstance(provenance, Mapping) and "traffic_class" in provenance:
                source = provenance
            if "traffic_class" in source:
                value = source["traffic_class"]
                if isinstance(value, str) and value in EnumDelegationTrafficClass:
                    return value
                return "unknown"
        return "unknown"

    def handle(
        self, request: ModelDelegateSkillTerminalProjection
    ) -> ModelWorkLedgerAppendRequest:
        return self._append_request(request, self._run_dimensions(request))

    def _append_request(
        self, request: ModelDelegateSkillTerminalProjection, dimensions: list[str]
    ) -> ModelWorkLedgerAppendRequest:
        # The run, rather than the delivery envelope or time, is the identity.
        # Both terminal topics share it, including re-enveloped redeliveries.
        request_id = uuid5(
            NAMESPACE_URL,
            f"onex:work-ledger:delegation:{request.correlation_id}",
        )
        lane = request.caller_lane
        if lane is None or caller_lane_refusal(lane) is not None:
            lane = "delegation"
        stamp = request.emitted_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        reason = self._reason(request)
        cells = [
            stamp,
            "STATUS",
            f"lane={lane}",
            "src=delegation",
            f"run={request.correlation_id}",
            f"model={quote(request.model_name, safe='-_.:/') or 'unreported'}",
            f"outcome={request.status}",
            f"quality_gate_passed={str(request.quality_gate_passed).lower()}",
            f"reason={quote(reason.reason, safe='-_.:/')}",
            f"reason_source={reason.source}",
            f"req={request_id}",
            "via=bus:delegation",
        ]
        cells.extend(dimensions)
        if request.ticket_id and ticket_id_refusal(request.ticket_id) is None:
            cells.append(f"ticket={request.ticket_id}")
        # A returned-to-caller disposition deliberately preserves the caller's
        # route policy. Keep the last attempt's separate evidence visible so
        # quota, missing-credential and gate refusals remain distinguishable.
        if request.status != "completed" and request.attempts:
            last = request.attempts[-1]
            if last.failure_class:
                cells.append(
                    "last_attempt_failure_class="
                    + quote(last.failure_class, safe="-_.:/")
                )
        if code := self._refusal_code(request):
            cells.append("refusal_code=" + quote(code, safe="-_."))
        if names := self._failed_checks(request):
            cells.append("failed_checks=" + quote(",".join(names), safe="-_.:,"))
        ceiling = _REQUEST_LIMIT.search(request.error_message)
        if reason.reason == EnumDelegationTerminalFailureCause.TIMEOUT.value:
            cells.extend(self._time_limit(request))
        # A run handed back to its caller was cut all the same (OMN-18925).
        if ceiling and not any(c.startswith("time_limit_seconds=") for c in cells):
            cells.append(f"time_limit_seconds={ceiling.group(1)}")
        cells.append("Delegation terminal observed")
        return ModelWorkLedgerAppendRequest(
            request_id=request_id,
            rows=" | ".join(cells),
            requested_by_lane=lane,
            requesting_host="delegation-bus",
            requested_at=request.emitted_at,
        )

    @staticmethod
    def _run_dimensions(request: ModelDelegateSkillTerminalProjection) -> list[str]:
        """What the run is counted by; a value the terminal lacks is left out.

        A tenant is written only as a UUID, because any other identity may be
        the customer's name. Absent provenance is unknown traffic, not a class.
        """
        cells = [f"task_type={quote(request.task_type, safe='-_.:/')}"]
        if request.provenance is not None:
            cells.append(f"traffic_class={request.provenance.traffic_class.value}")
        if tenant := parse_tenant_uuid(request.tenant_id):
            cells.append(f"tenant_id={tenant}")
        return cells

    @staticmethod
    def _refusal_code(
        request: ModelDelegateSkillTerminalProjection,
    ) -> str | None:
        """The code of a refusal before dispatch; never any of its prose."""
        if (
            request.terminal_failure_cause
            is not EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
        ):
            return None
        if request.terminal_failure_reason:
            return request.terminal_failure_reason
        if request.budget_refusal is not None:
            return request.budget_refusal.reason.value
        # The handler's refusals open their message with the code and a colon.
        leading = _LEADING_CODE.match(request.error_message)
        return leading.group(1) if leading else "unreported"

    @staticmethod
    def _time_limit(request: ModelDelegateSkillTerminalProjection) -> list[str]:
        """The limit that ended a timed-out run: the provider call's, else the request's.

        A provider timeout ends the run as ``failed``, and only the message of the
        last attempt (or of the run) holds the call's own limit. Its number is read, no other word.
        """
        last = request.attempts[-1] if request.attempts else request
        if limit := _PROVIDER_LIMIT.search(last.error_message):
            return [f"provider_time_limit_seconds={float(limit.group(1)):g}"]
        if request.budget_evidence is not None:
            return [
                "time_limit_seconds="
                f"{request.budget_evidence.execution_timeout_seconds}"
            ]
        return []

    @staticmethod
    def _failed_checks(
        request: ModelDelegateSkillTerminalProjection,
    ) -> tuple[str, ...]:
        if request.status == "completed" or request.quality_gate_passed:
            return ()
        # The terminal's own evaluations decide first, then the last attempt
        # the gate refused, then the terminal's reason categories.
        names = failed_check_names(rule_evaluations=request.rule_evaluations)
        if names:
            return names
        for attempt in reversed(request.attempts):
            record = attempt.gate_record
            if record is not None and not record.passed:
                return failed_check_names(
                    rule_evaluations=record.checks_evaluated,
                    check_names=record.checks_failed,
                    failure_reasons=record.failure_reasons,
                )
        # A check that is not a rule is named only by the gate's own reasons, which the terminal carries as its failed
        # acceptance criteria.
        return failed_check_names(
            failure_reasons=request.quality_gates_failed
        ) or failed_check_names(failure_reasons=request.failed_acceptance_criteria)

    @staticmethod
    def _reason(
        request: ModelDelegateSkillTerminalProjection,
    ) -> ModelDelegationLedgerReason:
        if request.terminal_failure_cause is not None:
            return ModelDelegationLedgerReason(
                reason=request.terminal_failure_cause.value,
                source="terminal_failure_cause",
            )
        if request.terminal_failure_reason:
            return ModelDelegationLedgerReason(
                reason=request.terminal_failure_reason,
                source="terminal_failure_reason",
            )
        if request.status == "timeout":
            return ModelDelegationLedgerReason(reason="timeout", source="status")
        if request.status == "completed" and request.quality_gate_passed is not False:
            return ModelDelegationLedgerReason(reason="none", source="status")
        # Earlier rejected rungs cannot classify a completed run. Reuse the
        # terminal response's resolver for older failed producers that report
        # evidence only on their attempt ladder or outer error.
        if request.status != "completed":
            cause = resolve_terminal_failure_cause(
                request.attempts, error_message=request.error_message
            )
            if cause is not None:
                return ModelDelegationLedgerReason(
                    reason=cause.value, source="failure_evidence"
                )
        if request.quality_gates_failed:
            return ModelDelegationLedgerReason(
                reason="quality_gate_refused", source="quality_gates_failed"
            )
        if request.status == "completed":
            return ModelDelegationLedgerReason(reason="none", source="status")
        return ModelDelegationLedgerReason(reason="unreported", source="unreported")
