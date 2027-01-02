# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Announce one code job: once before its first model call, once when it ends, and once traced after it (OMN-28279).

A publish that fails never costs the job its result: the failure is kept in
``record``, which the loop receipt carries. A second delivery of a request never
gets here, because ``claim_loop_receipt`` refuses it first. A resumed loop sends
one more traced event, of its own calls only, and neither of the two others.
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
    ChecksWithTurn,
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
        key: str = "",
    ) -> None:
        said = "published"
        try:
            # Built in here: a fault in measuring must not cost the job either.
            self._publisher.publish(code_job_topic(role), build())
        except CodeJobEventsNotConfiguredError:
            said = "not_configured"
        except Exception as exc:
            said = f"failed: {type(exc).__name__}: {exc}"[:300]
        self.record[key or role] = said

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
        *,
        segment: int,
        first_turn: int,
        other_checks: ChecksWithTurn,
    ) -> None:
        """``checks`` are the last run of the parent tests, not the one at the join.

        ``kept_suite`` is the last whole suite that still belongs to the code, or None.
        ``replies`` are the calls of this ``segment``, the first of them in ``first_turn``.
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
                segment=segment,
                first_turn=first_turn,
                other_checks=other_checks,
            )

        key = ""
        if segment == 1:
            self._publish("ended", lambda: CODE_JOB_CLOSE.handle(request()).ended)
        else:
            key = f"traced-{segment}"
        self._publish("traced", lambda: CODE_JOB_CLOSE.handle(request()).traced, key)


__all__ = ["CodeJobAnnouncer"]
