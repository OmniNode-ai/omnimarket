# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Announce one code job: once before its first model call, once when it ends, and once traced after it (OMN-28279).

A publish that fails never costs the job its result: the failure is kept in
``record``, which the loop receipt carries. A second delivery of a request never
gets here, because ``claim_loop_receipt`` refuses it first, and a resumed loop
announces nothing, so one correlation id has at most one set of three events.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Literal

from omnimarket.handlers.code_job_event_publisher import (
    CodeJobEventsNotConfiguredError,
)
from omnimarket.models.model_code_job_event import (
    ModelCodeJobEnded,
    ModelCodeJobPlanned,
    ModelCodeJobTraced,
)
from omnimarket.nodes.contract_topics import code_job_topic
from omnimarket.nodes.node_delegated_code_edit_orchestrator.close_service import (
    CODE_JOB_CLOSE,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.final_tests import (
    final_tests_of_suite,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_code_job_close import (
    ModelCodeJobClose,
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
    """The three events of one job and what became of each publish."""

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
        role: Literal["planned", "ended", "traced"],
        build: Callable[
            [], ModelCodeJobPlanned | ModelCodeJobEnded | ModelCodeJobTraced
        ],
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

        def request() -> ModelCodeJobClose:
            # Built inside the publish: a fault in measuring must not cost the job either.
            return ModelCodeJobClose(
                planned=ModelCodeJobPlanned.model_validate(self._fields()),
                caller_lane=self._request.caller_lane,
                ticket=self._request.ticket,
                status=status,
                replies=tuple(replies),
                checks=tuple(checks),
                final_tests=final_tests_of_suite(kept_suite),
            )

        self._publish("ended", lambda: CODE_JOB_CLOSE.handle(request()).ended)
        self._publish("traced", lambda: CODE_JOB_CLOSE.handle(request()).traced)


__all__ = ["CodeJobAnnouncer", "ended_status"]
