# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Recover an outer delegation when its inner terminal outlives the runtime."""

import logging
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from omnibase_core.models.delegation.wire import (
    ModelDelegationFailed,
    ModelDelegationResult,
)

from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillCompleted,
    ModelDelegateSkillFailed,
    delegate_skill_terminal_from_response,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    _response_from_result,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_late_answer import (
    ModelDelegationLateAnswer,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_reap_context import (
    DELEGATION_RUNTIME_INSTANCE_ID,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    ProtocolDelegationRecoveryPort,
    claim_store_call,
    resolve_delegation_claim_store,
)

logger = logging.getLogger(__name__)


class HandlerDelegationRecovery:
    """A permanent subscription replaces the waiter a restart destroyed."""

    def __init__(self, *, port: ProtocolDelegationRecoveryPort | None = None) -> None:
        self._port = port

    async def handle(
        self, result: ModelDelegationResult
    ) -> ModelDelegateSkillCompleted | ModelDelegateSkillFailed | None:
        if self._port is None:
            self._port = resolve_delegation_claim_store()
        # The inner workflow has several bus hops, so its final event's parent
        # is not the initial command. Join only an unambiguous correlation.
        claims, _ = await claim_store_call(
            partial(self._port.pending_claims, correlation_id=result.correlation_id)
        )
        if len(claims) != 1:
            if not claims:
                await claim_store_call(partial(self._keep_if_run_closed, result))
            return None
        claim = claims[0]
        ctx = claim.context
        now = datetime.now(UTC)
        if now >= ctx.deadline_at:
            # OMN-28167: past the budget and not yet closed: keep the answer.
            await claim_store_call(
                partial(self._keep, result, claim.delivery_id, ctx.tenant_id)
            )
            return None
        if (
            ctx.request is None
            or ctx.runtime_instance_id is None
            or ctx.runtime_instance_id == DELEGATION_RUNTIME_INSTANCE_ID
            or (
                result.tenant_id is not None
                and ctx.tenant_id is not None
                and result.tenant_id != ctx.tenant_id
            )
        ):
            return None
        raw = result.model_dump(mode="python")
        raw["status"] = (
            "failed"
            if isinstance(result, ModelDelegationFailed) or result.failure_reason
            else "completed"
        )
        terminal = delegate_skill_terminal_from_response(
            _response_from_result(
                ctx.request,
                raw,
                tenant_id=ctx.tenant_id,
                queue_wait_ms=None,
                execution_duration_ms=max(
                    0, int((now - claim.claimed_at).total_seconds() * 1000)
                ),
                budget_evidence=result.budget_evidence or ctx.budget_evidence,
                budget_source=ctx.budget_source,
            )
        ).model_copy(
            update={
                "command_id": claim.delivery_id,
                "ticket_id": ctx.ticket_id,
                "caller_lane": ctx.caller_lane,
                "session_id": ctx.session_id,
            }
        )
        record: dict[str, object] = {
            "cls": type(terminal).__name__,
            "data": terminal.model_dump(mode="json"),
        }
        outcome, _ = await claim_store_call(
            partial(
                self._port.record_terminal,
                delivery_id=claim.delivery_id,
                terminal=record,
            )
        )
        return terminal if outcome.won else None

    def _keep_if_run_closed(self, result: ModelDelegationResult) -> None:
        """OMN-28167: the run already has its terminal; keep a late answer."""
        assert self._port is not None
        closed = self._port.closed_run(correlation_id=result.correlation_id)
        if closed is None:
            return
        delivery_id, held = closed
        data = held.get("data")
        if not isinstance(data, dict) or data.get("status") == "completed":
            return
        tenant_id = data.get("tenant_id")
        self._keep(result, delivery_id, None if tenant_id is None else str(tenant_id))

    def _keep(
        self, result: ModelDelegationResult, delivery_id: UUID, tenant_id: str | None
    ) -> None:
        assert self._port is not None
        if isinstance(result, ModelDelegationFailed) or result.failure_reason:
            return
        if (
            result.tenant_id is not None
            and tenant_id is not None
            and result.tenant_id != tenant_id
        ):
            return
        self._port.keep_late_answer(
            ModelDelegationLateAnswer(
                correlation_id=result.correlation_id,
                delivery_id=delivery_id,
                tenant_id=tenant_id,
                task_type=result.task_type,
                content=result.content,
                model_used=result.model_used,
                latency_ms=result.latency_ms,
                received_at=datetime.now(UTC),
            )
        )
        logger.info(
            "Kept an answer that arrived after the budget, correlation_id=%s",
            result.correlation_id,
        )
