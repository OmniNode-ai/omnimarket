# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Announce one code job: once before its first model call, once when it ends (OMN-28279).

A publish that fails never costs the job its result: the failure is kept in
``record``, which the loop receipt carries. A second delivery of a request never
gets here, because ``claim_loop_receipt`` refuses it first, and a resumed loop
announces nothing, so one correlation id has at most one pair of events.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Literal

from omnimarket.handlers.code_job_event_publisher import (
    CodeJobEventsNotConfiguredError,
)
from omnimarket.models.model_code_job_event import (
    EnumCodeJobEnd,
    ModelCodeJobEnded,
    ModelCodeJobPlanned,
)
from omnimarket.nodes.contract_topics import code_job_topic
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.final_tests import (
    final_tests_of_suite,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_code_job_record import (
    ModelCodeJobRecord,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    EnumCodeEditStatus,
    ModelCheckResult,
    ModelDelegatedCodeEditRequest,
    ModelTurnReply,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.protocols.protocol_delegated_code_edit_ports import (
    ProtocolCodeJobEventPublisher,
)


def ended_status(
    status: EnumCodeEditStatus, replies: Sequence[ModelTurnReply]
) -> EnumCodeEditStatus:
    """``cut_off`` when the last model call the job needed was cut off by time.

    A passed job stays passed, and a fault of the environment stays one.
    """
    kept = (EnumCodeEditStatus.ACCEPTED, EnumCodeEditStatus.INFRA_ERROR)
    if status in kept or not replies or not replies[-1].cut_off:
        return status
    return EnumCodeEditStatus.CUT_OFF


class CodeJobAnnouncer:
    """The two events of one job and what became of each publish."""

    def __init__(
        self,
        request: ModelDelegatedCodeEditRequest,
        job: ModelCodeJobRecord,
        units: int,
        publisher: ProtocolCodeJobEventPublisher,
    ) -> None:
        self._request = request
        self._job = job
        self._units = units
        self._publisher = publisher
        self.record: dict[str, str] = {}

    def _fields(self) -> dict[str, object]:
        size = self._job.size_of_work
        limit = self._job.limit.expected_answer_tokens
        return {
            "correlation_id": self._request.correlation_id,
            "observed_at": datetime.now(UTC),
            "size_of_work": size.expected_answer_tokens if size else None,
            "functions_to_write": size.functions_to_write if size else None,
            "limit_used": "unknown" if limit is None else limit,
            "fit": self._job.fit,
            # A job that is not split is one part.
            "number_of_parts": self._units or 1,
        }

    def _publish(
        self,
        role: Literal["planned", "ended"],
        build: Callable[[], ModelCodeJobPlanned],
    ) -> None:
        try:
            # Built in here: a fault in measuring must not cost the job either.
            self._publisher.publish(code_job_topic(role), build())
        except CodeJobEventsNotConfiguredError:
            self.record[role] = "not_configured"
        except Exception as exc:
            self.record[role] = f"failed: {type(exc).__name__}: {exc}"[:300]
        else:
            self.record[role] = "published"

    def planned(self) -> None:
        self._publish(
            "planned", lambda: ModelCodeJobPlanned.model_validate(self._fields())
        )

    def ended(
        self,
        status: EnumCodeEditStatus,
        replies: Sequence[ModelTurnReply],
        checks: Sequence[ModelCheckResult],
        kept_suite: Sequence[ModelCheckResult] | None,
    ) -> None:
        """``checks`` are the last run of the parent tests, not the one at the join.

        ``kept_suite`` is the last whole suite that still belongs to the code, or None.
        """
        passed = all(check.status == "passed" for check in checks)
        served = next((r for r in reversed(replies) if r.model), None)
        end = {
            EnumCodeEditStatus.ACCEPTED: EnumCodeJobEnd.PASSED,
            EnumCodeEditStatus.CUT_OFF: EnumCodeJobEnd.CUT_OFF,
        }.get(status, EnumCodeJobEnd.FAILED)
        self._publish(
            "ended",
            lambda: ModelCodeJobEnded.model_validate(
                {
                    **self._fields(),
                    "model_key": served.model if served else "",
                    "backend_id": served.backend_id if served else "",
                    "parent_tests": "not_run"
                    if not checks
                    else ("passed" if passed else "failed"),
                    "end": end,
                    "status": status,
                    "final_tests": final_tests_of_suite(kept_suite),
                    "cut_off_calls": sum(
                        r.cut_off + r.earlier_cut_off for r in replies
                    ),
                }
            ),
        )


__all__ = ["CodeJobAnnouncer", "ended_status"]
